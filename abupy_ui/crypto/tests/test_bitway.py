import unittest
from unittest.mock import patch

from abupy_ui.crypto.bitway import fetch_bitway


class BitwayTests(unittest.TestCase):
    minute = 1800000000000
    ticker = {"symbol": "ALPHA_778USDT", "closeTime": minute - 15000,
              "lastPrice": "4.2", "openPrice": "4.00"}

    @staticmethod
    def packet(data):
        return {"success": True, "code": "000000", "data": data}

    def test_alpha_candles_use_confirmed_minute_closes_and_true_ticker_time(self):
        minute = self.minute
        def bar(t, close):
            return [str(t), "4", "5", "3", close, "17", str(t + 59999)]
        rows = [bar(minute, "4.3"), bar(minute - 60000, "4.2"), bar(minute + 60000, "8"),
                bar(minute - 120000, "NaN")]
        def market(url, params):
            self.assertEqual(params["symbol"], "ALPHA_778USDT")
            if url.endswith("/ticker"):
                return self.packet(self.ticker), minute + 1000
            self.assertTrue(url.endswith("/klines"))
            self.assertEqual(params["interval"], "1m")
            self.assertGreaterEqual(params["limit"], 81)
            return self.packet(rows), minute + 1000
        with patch("abupy_ui.crypto.bitway._get", market), patch("time.time", return_value=minute / 1000 + 2):
            q = fetch_bitway("BTW")
        self.assertEqual((q["price"],q["ts"],q["open"]), (4.2, minute-15000, 4.0))
        self.assertEqual((q["source"],q["currency"]), ("Binance Alpha", "USDT"))
        self.assertEqual(q["points"], [[minute - 60000, 4.2],[minute,4.3]])
        self.assertEqual(q["closed"], [[minute - 60000,4.2]])

    def test_rejects_other_instruments_errors_and_future_data(self):
        minute = self.minute
        for tick in (dict(self.ticker, symbol="BTWUSDT"),dict(self.ticker,lastPrice="Infinity"),
                     dict(self.ticker, closeTime=minute+100000)):
            with self.subTest(tick=tick), patch("time.time",return_value=minute/1000), \
                    patch("abupy_ui.crypto.bitway._get", return_value=(self.packet(tick),minute)), \
                    self.assertRaises(ValueError):
                fetch_bitway("BTW")
        with patch("abupy_ui.crypto.bitway._get", return_value=({"success": False, "code":"013001"}, minute)), \
                self.assertRaises(ValueError):
            fetch_bitway("BTW")
        with patch("abupy_ui.crypto.bitway._get") as get, self.assertRaises(ValueError):
            fetch_bitway("BTC")
        get.assert_not_called()
