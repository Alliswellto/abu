import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from abupy_ui.crypto.equities import _quote, fetch_equity


def stamp(utc):
    return int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp())


def fixture(periods, bars, tick=None):
    meta = {"symbol":"MU", "currency":"USD", "dataGranularity":"1m",
            "exchangeTimezoneName":"America/New_York", "instrumentType":"EQUITY",
            "tradingPeriods":[[{"start":a, "end":b}] for a,b in periods],
            "previousClose":99, "chartPreviousClose":80}
    if tick:
        meta.update(regularMarketTime=tick[0],regularMarketPrice=tick[1])
    return {"chart":{"result":[{"meta":meta, "timestamp":[b[0] for b in bars],
                                "indicators":{"quote":[{"open":[b[1] for b in bars],
                                                        "close":[b[2] for b in bars]}]}}]}}


class EquityTests(unittest.TestCase):
    def test_half_day_and_holiday_premarket_select_last_actual_session(self):
        # Friday after Thanksgiving; Monday's session has no regular data yet.
        first = stamp("2026-11-27T14:30")
        end = stamp("2026-11-27T18:00")
        monday = stamp("2026-11-30T14:30")
        packet = fixture([(first,end), (monday,monday+23400)],
                         [(first-60,20,20), (first,99.25,100), (first+120,100,102),
                          (end-60,102,102.5), (end,102.5,103), (end+3600,2,2),
                          (monday-60,8,8)], (end+1,103.1))
        q = _quote("MU", packet, now=monday - 30)
        self.assertEqual((q["sessionStart"],q["sessionEnd"]), (first*1000,end*1000))
        self.assertEqual(q["points"], [[first*1000,100],[(first+120)*1000,102],[(end-60)*1000,102.5]])
        self.assertEqual(q["closed"], q["points"])
        self.assertEqual((q["price"],q["ts"],q["open"],q["previousClose"]), (103.1,(end+1)*1000,99.25,99))
        self.assertEqual(q["currency"], "USD")

    def test_delayed_quotes_use_feed_time_and_skip_null_bars(self):
        start = stamp("2026-07-06T13:30")
        end = stamp("2026-07-06T20:00")
        packet = fixture([(start,end)], [(start,10,11),(start+60,None,None),
                                         (start+120,12,12.9),(start+149,None,13)], (start+147,12.8))
        q = _quote("MU",packet,now=start+960)
        self.assertEqual((q["sessionStart"],q["sessionEnd"]), (start*1000,end*1000))
        self.assertEqual((q["ts"],q["price"]), ((start+149)*1000,13))
        self.assertEqual(q["closed"], [[start*1000,11]])
        self.assertEqual(q["points"][-1], [(start+120)*1000,13])

    def test_previous_day_stale_metadata_does_not_replace_todays_prices(self):
        start = stamp("2026-12-10T14:30")
        end = start + 23400
        packet = fixture([(start-86400,end-86400),(start,end)], [(start+60,5,6)], (end-86400,100))
        q = _quote("MU",packet,now=start+75)
        self.assertEqual((q["price"],q["ts"]), (6,(start+60)*1000))
        self.assertIsNone(q["open"])
        self.assertIsNone(q["previousClose"])
        self.assertEqual(q["closed"], [])

    def test_duplicate_latest_timestamp_keeps_last_observation_and_original_open(self):
        start = stamp("2026-12-10T14:30")
        packet = fixture([(start,start+23400)], [(start,50,51), (start,None,52), (start+60,51,53)])
        q = _quote("MU",packet,now=start+90)
        self.assertEqual(q["open"], 50)
        self.assertEqual(q["closed"], [[start*1000,52]])
        self.assertEqual(q["price"], 53)

    def test_missing_previous_close_prefers_previous_session_auction_over_last_minute(self):
        start = stamp("2026-12-10T14:30")
        end = start + 23400
        prior_end = end - 86400
        packet = fixture([(start-86400,prior_end), (start,end)],
                         [(prior_end-60,9,10), (prior_end,10,11.25), (start,12,13)], (start+30,13.1))
        packet["chart"]["result"][0]["meta"]["previousClose"] = None
        self.assertEqual(_quote("MU",packet,start+60)["previousClose"], 11.25)

    def test_missing_auction_uses_prior_trading_day_daily_close_and_ignores_adjusted_close(self):
        start = stamp("2026-12-14T14:30")
        friday = start - 3*86400
        packet = fixture([(friday,friday+23400), (start,start+23400)],
                         [(friday+23340,10,10.2),(start,11,11.2)], (start+20,11.3))
        del packet["chart"]["result"][0]["meta"]["previousClose"]
        daily = fixture([(friday,friday+23400)],
                        [(friday-86400,8,9), (friday,10,10.5), (start,11,11.3)])
        daily["chart"]["result"][0]["meta"]["dataGranularity"] = "1d"
        daily["chart"]["result"][0]["indicators"]["adjclose"] = [{"adjclose": [7,8,9]}]
        with patch("abupy_ui.crypto.equities._chart", side_effect=[packet, daily]), patch("time.time", return_value=start+60):
            q = fetch_equity("MU")
        self.assertEqual(q["previousClose"], 10.5)

    def test_future_and_wrong_identity_or_empty_response_fail_closed(self):
        start = stamp("2026-12-11T14:30")
        packet = fixture([(start,start+23400)],[(start,10,10)])
        for symbol, data, now in [("NVDA",packet,start+60),("MU",packet,start-30),
                                  ("MU",{"chart":{"result":None,"error":{"code":"bad"}}},start)]:
            with self.subTest(symbol=symbol, now=now), self.assertRaises(ValueError):
                _quote(symbol,data,now)
        with patch("urllib.request.urlopen") as transport:
            with self.assertRaises(ValueError):
                fetch_equity("../AAPL")
            transport.assert_not_called()
