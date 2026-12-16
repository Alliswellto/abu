import hashlib
import hmac
import io
import json
import os
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit
from unittest.mock import patch

from abupy_ui.crypto import binance
from abupy_ui.crypto.live_errors import Rejected, Uncertain


class BinanceOrdersTest(unittest.TestCase):
    client = "d3fac412"
    ack = {"symbol": "ETHUSDT", "orderId": 87427, "clientOrderId": client}
    order = dict(market="spot", action="buy", symbol="ETH", quantity="0.123", price="1500.04")

    def setUp(self):
        # Only fixture credentials ever reach the mock transport.
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"BINANCE_API_KEY": "sample-key", "BINANCE_API_SECRET": "sample-secret"}).start()
        self.send = patch.object(binance._opener, "open").start()
        patch.object(binance.time, "time", return_value=1600000000.123).start()

    def respond(self, *items):
        self.send.side_effect = [item if isinstance(item, BaseException) else
                                 io.BytesIO(json.dumps(item).encode()) for item in items]

    def exchange_error(self, code, msg, status=400):
        return HTTPError("https://api.binance.com", status, "Error", {},
                         io.BytesIO(json.dumps({"code": code, "msg": msg}).encode()))

    def sent(self, index):
        args, kwargs = self.send.call_args_list[index]
        req = args[0]
        self.assertGreater(kwargs["timeout"], 0)
        self.assertEqual(req.get_header("X-mbx-apikey"), "sample-key")
        url = urlsplit(req.full_url)
        payload = req.data.decode() if req.data else url.query
        params, signature = payload.rsplit("&signature=", 1)
        self.assertEqual(signature, hmac.new(b"sample-secret", params.encode(), hashlib.sha256).hexdigest())
        fields = dict(parse_qsl(params))
        self.assertEqual(fields["timestamp"], "1600000000123")
        return req.get_method(), url.scheme + "://" + url.netloc + url.path, fields

    def test_unsupported_symbol_cannot_reach_any_request(self):
        with patch.object(binance, "_request", side_effect=AssertionError("unexpected API request")) as request:
            for market, action in (("spot", "buy"), ("perp", "open_short")):
                with self.subTest(market=market), self.assertRaises(Rejected):
                    binance.place(dict(self.order, market=market, action=action, symbol="SOL"), self.client)
            request.assert_not_called()
        self.send.assert_not_called()

    def test_signed_spot_limit_preserves_base_units(self):
        self.respond(self.ack)
        self.assertEqual(binance.place(self.order, self.client),
                         {"orderId": "87427", "clientId": self.client, "status": "submitted"})
        method, url, fields = self.sent(0)
        self.assertEqual((method, url), ("POST", "https://api.binance.com/api/v3/order"))
        self.assertEqual({k: fields[k] for k in ("side", "type", "symbol", "price", "quantity",
                                                  "timeInForce", "newClientOrderId")},
                         dict(side="BUY", type="LIMIT", symbol="ETHUSDT", price="1500.04",
                              quantity="0.123", timeInForce="GTC", newClientOrderId=self.client))
        self.assertNotIn("reduceOnly", fields)
        self.assertNotIn("positionSide", fields)

    def test_futures_side_and_close_guards_match_account_mode(self):
        for hedge in (True, False):
            for action, side, position in (("open_long", "BUY", "LONG"), ("close_long", "SELL", "LONG"),
                                           ("open_short", "SELL", "SHORT"), ("close_short", "BUY", "SHORT")):
                with self.subTest(hedge=hedge, action=action):
                    self.send.reset_mock()
                    self.respond({"dualSidePosition": hedge}, self.ack)
                    binance.place(dict(self.order, market="perp", action=action), self.client)
                    self.assertEqual(self.sent(0)[:2], ("GET", "https://fapi.binance.com/fapi/v1/positionSide/dual"))
                    method, endpoint, fields = self.sent(1)
                    self.assertEqual((method, endpoint), ("POST", "https://fapi.binance.com/fapi/v1/order"))
                    self.assertEqual((fields["side"], fields["quantity"]), (side, "0.123"))
                    self.assertEqual(fields.get("positionSide", "BOTH"), position if hedge else "BOTH")
                    self.assertEqual(fields.get("reduceOnly"), "true" if not hedge and action.startswith("close_") else None)

    def test_mode_failure_sends_no_order(self):
        for mode in ({"dualSidePosition": "maybe"}, URLError("sample-secret")):
            with self.subTest(mode=type(mode)):
                self.send.reset_mock()
                self.respond(mode)
                with self.assertRaises(Rejected) as error:
                    binance.place(dict(self.order, market="perp", action="close_short"), self.client)
                self.assertNotIn("sample-secret", str(error.exception))
                self.assertEqual(self.send.call_count, 1)

    def test_uncertain_submission_never_retries_and_exposes_no_raw_response(self):
        for response in (self.exchange_error(-1007, "sample-secret"), self.exchange_error(-123456, "unknown"),
                         self.exchange_error(-2010, "Duplicate order sent."), self.exchange_error(-2010, "503", 503),
                         URLError("sample-secret"), {"orderId": 99, "clientOrderId": "different"}, {}):
            with self.subTest(response=type(response)):
                self.send.reset_mock()
                self.respond(response)
                with self.assertRaises(Uncertain) as error:
                    binance.place(self.order, self.client)
                self.assertNotIn("sample-secret", str(error.exception))
                self.assertEqual(self.send.call_count, 1)

    def test_recognized_filter_rejection_and_missing_credentials(self):
        self.respond(self.exchange_error(-1013, "Filter failure: LOT_SIZE"))
        with self.assertRaises(Rejected):
            binance.place(self.order, self.client)
        with patch.dict(os.environ, {"BINANCE_API_SECRET": ""}):
            self.assertFalse(binance.configured())
            with self.assertRaises(Rejected):
                binance.place(self.order, self.client)
        self.assertEqual(self.send.call_count, 1)

    def test_lookup_uses_original_client_id_on_correct_market(self):
        self.respond(dict(self.ack, status="PARTIALLY_FILLED"), self.exchange_error(-2013, "Order does not exist."))
        order = dict(self.order, market="perp")
        self.assertEqual(binance.lookup(order, self.client),
                         {"orderId":"87427", "clientId":self.client, "status":"PARTIALLY_FILLED"})
        method, url, fields = self.sent(0)
        self.assertEqual((method, url), ("GET", "https://fapi.binance.com/fapi/v1/order"))
        self.assertEqual(fields["origClientOrderId"], self.client)
        self.assertIsNone(binance.lookup(self.order, self.client))
        self.assertEqual(self.sent(1)[:2], ("GET", "https://api.binance.com/api/v3/order"))
