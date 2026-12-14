import unittest
from datetime import datetime, timezone
from http.client import RemoteDisconnected
from socket import timeout as SocketTimeout
from ssl import SSLCertVerificationError, SSLEOFError, SSLError
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from abupy_ui.crypto.candles import candle_intervals, fetch_candles


def ms(utc):
    return int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp() * 1000)


class CandlesTest(unittest.TestCase):
    def test_supported_intervals_are_actual_and_unknown_instruments_fail(self):
        self.assertIn("4h", candle_intervals("SOL","okx","perp"))
        self.assertIn("3m", candle_intervals("BTW","gate","perp"))
        self.assertIn("1d", candle_intervals("MU"))
        self.assertNotIn("4h", candle_intervals("MU"))
        for args in [("???","okx","spot","1m"),("BTC","other","spot","1m"),
                     ("BTC","gate","bad","1m"),("BTC","gate","spot","9m")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                fetch_candles(*args)

    def test_binance_market_selection_and_ohlcv_validation(self):
        t = ms("2026-12-11T10:00")
        def row(start, volume):
            return [start,"98","110","94","105",volume,start+59999]
        for symbol, getter, source in [("BTC","public_get","Binance"),("BTW","alpha_get","Binance Alpha")]:
            rows = [row(t+60000,0),row(t,"12.3"),row(t-60000,None),row(t-120000,-3)]
            with patch("abupy_ui.crypto.candles."+getter, return_value=(rows,t+62000)) as request:
                result=fetch_candles(symbol,"binance","perp","1m")
            self.assertEqual(result["source"],source)
            self.assertEqual(result["volumeUnit"],symbol)
            self.assertEqual(result["bars"][0],dict(t=t,end=t+60000,o=98,h=110,l=94,c=105,v=12.3,closed=True))
            self.assertEqual(len(result["bars"]),2)
            self.assertFalse(result["bars"][-1]["closed"])
            if symbol=="BTC": self.assertIn("fapi.binance.com",request.call_args.args[0])

    def test_gate_confirmation_and_contract_volume(self):
        t = ms("2026-12-11T10:00")
        spot = [[str(t//1000),"10102","104","106","98","100","99","false"]]
        perp = [{"t":t//1000,"o":"101","h":"110","l":"97","c":"106","v":"1500"}]
        for market,rows,unit,confirmed in [("spot",spot,"ETH",False),("perp",perp,"张",True)]:
            with patch("abupy_ui.crypto.candles.gate_get",return_value=(rows,t+360000)):
                result=fetch_candles("ETH","gate",market,"5m")
            self.assertEqual(result["bars"][0]["closed"],confirmed)
            self.assertEqual(result["bars"][0]["v"],99 if market=="spot" else 1500)
            self.assertEqual(result["volumeUnit"],unit)

    def test_okx_utc_daily_opening_time_and_explicit_confirm(self):
        t=ms("2026-12-10T00:00")
        rows=[[str(t),"10","12","8","11","55","550","600","1"],
              [str(t-86400000),"10","12","8","11","55","550","600","0"]]
        with patch("abupy_ui.crypto.candles.public_get",return_value=({"code":"0","data":rows},t+86400000)) as get:
            result=fetch_candles("ADA","okx","perp","1d")
        self.assertEqual(get.call_args.args[1]["bar"], "1Dutc")
        self.assertEqual([bar["closed"] for bar in result["bars"]], [False,True])
        self.assertEqual(result["bars"][0]["v"],55)
        self.assertEqual(result["volumeUnit"],"张")

    def test_okx_candles_retry_once_on_timeout_or_eof(self):
        t = ms("2026-12-10T00:00")
        row = [str(t), "10", "12", "8", "11", "55", "550", "600", "1"]
        reply = ({"code": "0", "data": [row]}, t + 1800000)
        for error in (TimeoutError(), SocketTimeout(), SSLEOFError(), RemoteDisconnected(),
                      URLError(SocketTimeout()), URLError(SSLEOFError())):
            with self.subTest(error=error), patch("abupy_ui.crypto.candles.time.sleep") as delay, \
                    patch("abupy_ui.crypto.candles.public_get", side_effect=[error, reply]) as get:
                result = fetch_candles("ETH", "okx", "perp", "30m")
                self.assertTrue(result["bars"][0]["closed"])
                self.assertEqual(get.call_count, 2)
                self.assertEqual(get.call_args_list[0], get.call_args_list[1])
                self.assertTrue(get.call_args.args[0].endswith("/market/candles"))
                delay.assert_called_once()
                self.assertTrue(0 < delay.call_args.args[0] < 1)

    def test_okx_retry_exhaustion_does_not_hide_second_failure(self):
        with patch("abupy_ui.crypto.candles.time.sleep") as delay, \
                patch("abupy_ui.crypto.candles.public_get", side_effect=[SSLEOFError(), TimeoutError()]) as get:
            with self.assertRaises(TimeoutError):
                fetch_candles("BTC", "okx", "spot", "1m")
            self.assertEqual(get.call_count, 2)
            delay.assert_called_once()

    def test_okx_http_certificate_and_payload_errors_never_retry(self):
        t = ms("2026-12-10T00:00")
        for error in (HTTPError("https://example.invalid", 504, "Gateway Timeout", {}, None),
                      URLError(SSLCertVerificationError()), SSLCertVerificationError(),
                      SSLError(), URLError("invalid host"), ValueError("invalid JSON")):
            with self.subTest(error=error), patch("abupy_ui.crypto.candles.public_get", side_effect=error) as get:
                with self.assertRaises(type(error)):
                    fetch_candles("ETH", "okx", "spot", "1m")
                get.assert_called_once()
        for packet in (None, {"code": "1"}, {"code": "0", "data": []}, {"code": "0", "data": [["bad"]]}):
            with self.subTest(packet=packet), patch("abupy_ui.crypto.candles.public_get", return_value=(packet, t)) as get:
                with self.assertRaises(ValueError):
                    fetch_candles("ETH", "okx", "perp", "1m")
                get.assert_called_once()

    def test_binance_timeouts_are_not_retried(self):
        with patch("abupy_ui.crypto.candles.public_get", side_effect=TimeoutError()) as get:
            with self.assertRaises(TimeoutError):
                fetch_candles("BTC", "binance", "spot", "1m")
            get.assert_called_once()

    def equity_packet(self, interval, starts, sessions, regular):
        meta=dict(symbol="MU",currency="USD",dataGranularity=interval,
                  exchangeTimezoneName="America/New_York",regularMarketTime=regular//1000,
                  tradingPeriods=[[{"start":a//1000,"end":b//1000}] for a,b in sessions])
        values={k:[v]*len(starts) for k,v in dict(open=100,high=105,low=95,close=102,volume=1300).items()}
        return {"chart":{"result":[dict(meta=meta,timestamp=[t//1000 for t in starts],
                                        indicators={"quote":[values]})]}}

    def test_equity_native_hours_end_at_early_close_and_delays_do_not_finalize(self):
        start=ms("2026-11-27T14:30")
        end=ms("2026-11-27T18:00")
        times=[start,start+7200000,start+10800000,end,end+3600000]
        packet=self.equity_packet("1h",times,[(start,end)],end-60000)
        # A post-close out-of-session row must not confirm the last half-hour.
        packet["chart"]["result"][0]["timestamp"].remove(end//1000)
        with patch("abupy_ui.crypto.candles.equity_chart",return_value=packet), patch("time.time",return_value=(end+3600000)/1000):
            result=fetch_candles("MU","okx","spot","1h")
        self.assertEqual([b["t"] for b in result["bars"]],times[:3])
        self.assertEqual(result["bars"][-1]["end"],end)
        self.assertFalse(result["bars"][-1]["closed"])
        self.assertEqual(result["volumeUnit"],"股")

    def test_daily_equity_uses_historical_exchange_session_and_official_daily_ohlcv(self):
        start=ms("2026-11-27T14:30")
        close=ms("2026-11-27T18:00")
        next_start=ms("2026-11-30T14:30")
        next_end=next_start+23400000
        day=self.equity_packet("1d",[start,next_start],[],next_start+60000)
        schedule=self.equity_packet("1h",[],[(start,close),(next_start,next_end)],next_start+60000)
        def get(symbol,interval,span):
            return day if interval=="1d" else schedule
        with patch("abupy_ui.crypto.candles.equity_chart",side_effect=get), patch("time.time",return_value=(next_start+600000)/1000):
            result=fetch_candles("MU","yahoo","spot","1d")
        self.assertEqual([b["end"] for b in result["bars"]],[close,next_end])
        self.assertEqual([b["closed"] for b in result["bars"]],[True,False])
        self.assertEqual(result["bars"][0]["v"],1300)
