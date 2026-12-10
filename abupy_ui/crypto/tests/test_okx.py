import base64
import hashlib
import io
import hmac
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from abupy_ui.crypto import okx
from abupy_ui.crypto.live_errors import Rejected, Uncertain


class OKXTests(unittest.TestCase):
    def setUp(self):
        self.client_id = "testOrder123"
        self.order = dict(market="spot", symbol="ETH", action="sell", quantity="0.10", price="2000.00")
        fake_env = {"OKX_API_KEY": "test-id", "OKX_API_SECRET": "test-secret",
                    "OKX_API_PASSPHRASE": "test-passphrase"}
        env = patch.object(okx.os, "environ", fake_env)
        self.env = env.start()
        self.addCleanup(env.stop)
        opening = patch.object(okx._opener, "open", autospec=True)
        self.open = opening.start()
        self.addCleanup(opening.stop)

    def sent(self, index=-1):
        request = self.open.call_args_list[index].args[0]
        headers = {k.upper(): v for k, v in request.header_items()}
        return request.get_method(), request.selector, request.data, headers

    def reply(self, packet, http_status=200):
        body = packet if isinstance(packet, bytes) else json.dumps(packet).encode()
        if http_status >= 300:
            return HTTPError("https://openapi.okx.com", http_status, "test response", {}, io.BytesIO(body))
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = http_status
        response.read.return_value = body
        return response

    def success(self, **fields):
        return self.reply({"code": "0", "data": [fields]})

    def accepted(self):
        return self.success(sCode="0", clOrdId=self.client_id, ordId="20261210")

    def test_only_declared_credentials_and_official_domains_enable_orders(self):
        self.assertTrue(okx.configured())
        self.env["OKX_REGION"] = "https://other.example/"
        self.assertFalse(okx.configured())
        with self.assertRaises(Rejected):
            okx.place(self.order, self.client_id)
        self.open.assert_not_called()
        self.env["OKX_REGION"] = "eu"
        self.open.return_value = self.accepted()
        okx.place(self.order, self.client_id)
        self.assertEqual(self.open.call_args.args[0].host, "eea.okx.com")
        self.env.pop("OKX_API_PASSPHRASE")
        self.assertFalse(okx.configured())

    def test_spot_signed_limit_order_and_exact_decimal_quantities(self):
        self.open.return_value = self.accepted()
        self.assertEqual(okx.place(self.order, self.client_id),
                         {"orderId": "20261210", "clientId": self.client_id, "status": "submitted"})
        method, path, body, headers = self.sent()
        self.assertEqual(self.open.call_args.args[0].host, "openapi.okx.com")
        self.assertGreater(self.open.call_args.kwargs["timeout"], 0)
        self.assertEqual((method, path), ("POST", "/api/v5/trade/order"))
        self.assertEqual(json.loads(body), {"instId":"ETH-USDT", "tdMode":"cash", "side":"sell",
                                           "ordType":"limit","px":"2000.00","sz":"0.10","clOrdId":self.client_id})
        timestamp = headers["OK-ACCESS-TIMESTAMP"]
        self.assertRegex(timestamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        signature = hmac.new(b"test-secret", (timestamp + method + path).encode() + body, hashlib.sha256)
        self.assertEqual(headers["OK-ACCESS-SIGN"], base64.b64encode(signature.digest()).decode())
        self.assertEqual(headers["OK-ACCESS-KEY"], "test-id")
        self.assertEqual(headers["OK-ACCESS-PASSPHRASE"], "test-passphrase")
        self.assertNotIn("test-secret", str(headers))
        self.assertEqual(headers["ACCEPT"], "application/json")
        self.assertTrue(headers["USER-AGENT"])

    def test_contract_hedge_and_net_sides_and_close_protection(self):
        for mode in ["long_short_mode","net_mode"]:
            for action, side, position in [("open_long","buy","long"), ("close_long","sell","long"),
                                          ("open_short","sell","short"), ("close_short","buy","short")]:
                with self.subTest(mode=mode, action=action):
                    self.open.reset_mock()
                    self.open.side_effect = [
                        self.success(posMode=mode, acctLv="2"), self.accepted()]
                    okx.place(dict(self.order, symbol="BTC", market="perp", action=action, quantity="2"), self.client_id)
                    config, trade = self.sent(0), self.sent(1)
                    self.assertEqual(config[:2], ("GET","/api/v5/account/config"))
                    body = json.loads(trade[2])
                    self.assertEqual((body["instId"],body["tdMode"],body["sz"],body["side"]),
                                     ("BTC-USDT-SWAP","cross","2",side))
                    if mode == "long_short_mode":
                        self.assertEqual(body["posSide"], position)
                        self.assertNotIn("reduceOnly", body)
                    elif action.startswith("close"):
                        self.assertIs(body["reduceOnly"], True)

    def test_preflight_fails_closed_for_unknown_mode_and_unsupported_reduce_only(self):
        for config in [dict(posMode="future_mode", acctLv="2"),dict(posMode="net_mode", acctLv="4")]:
            with self.subTest(config=config):
                self.open.reset_mock()
                self.open.return_value = self.success(**config)
                with self.assertRaises(Rejected):
                    okx.place(dict(self.order, market="perp",action="close_short"), self.client_id)
                self.assertEqual(self.open.call_count, 1)

    def test_explicit_rejection_is_safe_to_display(self):
        self.open.return_value = self.reply(
            {"code":"1","data":[{"sCode":"51008","sMsg":"test-secret"}]})
        with self.assertRaises(Rejected) as problem:
            okx.place(self.order, self.client_id)
        self.assertIn("51008", str(problem.exception))
        self.assertNotIn("test-secret", str(problem.exception))

    def test_uncertain_acknowledgements_never_resend(self):
        responses = [TimeoutError("test-secret"), self.reply(b"not JSON"), self.reply({}, 302),
                     self.reply({"code":"50004","data":[]},400), self.reply({"code":"0","data":[]}),
                     self.reply({"code":"1","data":[{"sCode":"51016"}]}),
                     self.reply({"code":"1","data":[{"sCode":"50071"}]}),
                     self.reply({"code":"1","data":[{"sCode":[] }]}),
                     self.reply({"code":"88888","data":[]}),
                     self.success(sCode="0", clOrdId="otherOrder", ordId="123")]
        for response in responses:
            with self.subTest(response=response):
                self.open.reset_mock()
                self.open.side_effect = [response]
                with self.assertRaises(Uncertain) as problem:
                    okx.place(self.order,self.client_id)
                self.assertNotIn("test-secret", str(problem.exception))
                self.assertEqual(self.open.call_count, 1)

    def test_lookup_signs_query_and_returns_venue_state(self):
        self.open.return_value = self.success(
            clOrdId=self.client_id, instId="ETH-USDT", ordId="32",state="partially_filled")
        found = okx.lookup(self.order, self.client_id)
        self.assertEqual(found, {"orderId":"32","clientId":self.client_id,"status":"partially_filled"})
        method,path,body,headers = self.sent()
        self.assertEqual((method,path), ("GET","/api/v5/trade/order?instId=ETH-USDT&clOrdId=testOrder123"))
        self.assertFalse(body)
        msg = (headers["OK-ACCESS-TIMESTAMP"] + "GET" + path).encode()
        self.assertEqual(headers["OK-ACCESS-SIGN"], base64.b64encode(hmac.digest(b"test-secret",msg,"sha256")).decode())
        self.open.return_value = self.reply({"code":"51603","data":[]})
        self.assertIsNone(okx.lookup(self.order, self.client_id))
        with self.assertRaises(Rejected):
            okx.lookup(self.order, "invalid&client")
