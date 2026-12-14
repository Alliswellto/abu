import unittest
from unittest.mock import patch

from abupy_ui.crypto import contract_data as data


class ContractDataTests(unittest.TestCase):
    pair = "ETH-USDT-SWAP"
    t = 1_796_601_600_000  # 2026-12-07 00:00 UTC
    minute = 60_000
    spec = dict(instId=pair, instType="SWAP", ctType="linear", settleCcy="USDT",
                ctValCcy="ETH", ctVal="0.1", ctMult="1", lotSz="0.01", minSz="0.01", tickSz="0.01")

    def setUp(self):
        self.trade = [[str(self.t), "104", "106", "102", "103", "3.75", "0.375", "39.1", "1"]]
        self.rate = [dict(instId=self.pair, instType="SWAP", fundingTime=str(self.t),
                          realizedRate="-0.00001", fundingRate="0.001")]
        self.mark = [[str(self.t), "104.16", "107", "101", "105.5", "1"]]
        self.instrument = [self.spec.copy()]
        self.as_of = self.t + 100*self.minute
        self.schedule = [dict(instId=self.pair, instType="SWAP", fundingTime=str(self.t + 480*self.minute),
                              nextFundingTime=str(self.t + 960*self.minute))]
        self.requests = []
        mock = patch.object(data, "public_get", side_effect=self.respond)
        mock.start()
        self.addCleanup(mock.stop)
        clock = patch.object(data.time, "time", return_value=(self.t + 1440*self.minute) / 1000)
        clock.start()
        self.addCleanup(clock.stop)

    def respond(self, url, params):
        self.requests.append((url, params))
        self.assertEqual(params["instId"], self.pair)
        if url.endswith("/instruments"):
            rows = self.instrument
        elif url.endswith("/funding-rate"):
            rows = self.schedule
        elif url.endswith("/funding-rate-history"):
            rows = self.rate
        elif url.endswith("/history-mark-price-candles"):
            rows = self.mark
        elif url.endswith("/history-candles"):
            rows = self.trade
        else:
            self.fail(url)
        return dict(code="0", data=rows), self.as_of

    def sample(self):
        return data.load_contract_sample("ETH", self.t, self.t + self.minute)

    def test_realized_funding_and_time_aligned_mark_open(self):
        sample = self.sample()
        self.assertEqual(sample["funding"], [dict(fundingTime=self.t, realizedRate="-0.00001", markPrice="104.16")])
        self.assertEqual(sample["bars"][0]["v"], 3.75)
        self.assertEqual(sample["instrument"], self.spec)
        self.assertEqual((sample["start"], sample["end"]), (self.t, self.t+self.minute))

    def test_missing_wrong_or_duplicate_funding_cannot_be_replaced_by_zero(self):
        valid = self.rate[0]
        for rates in ([], [valid, valid], [dict(valid, realizedRate="")],
                      [dict(valid, realizedRate="NaN")], [dict(valid,instId="BTC-USDT-SWAP")]):
            with self.subTest(rates=rates), self.assertRaises(ValueError):
                self.rate = rates
                self.sample()

    def test_no_funding_due_between_verified_settlements(self):
        opening = self.t + self.minute
        self.trade[0][0] = str(opening)
        sample = data.load_contract_sample("ETH", opening, opening+self.minute)
        self.assertEqual(sample["funding"], [])
        self.assertFalse(any(url.endswith("/history-mark-price-candles") for url, _ in self.requests))

    def test_mark_must_be_settled_and_match_exact_minute(self):
        for field, value in ((0,str(self.t-self.minute)), (1,"0"), (-1,"0")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.mark = [[str(self.t), "104.16", "107", "101", "105.5", "1"]]
                self.mark[0][field] = value
                self.sample()

    def test_spec_must_be_positive_and_correct_linear_contract(self):
        for field, value in (("ctVal","0"), ("ctMult",""), ("ctValCcy","BTC"),
                             ("lotSz","NaN"), ("settleCcy","USD"), ("ctType","inverse")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.instrument = [dict(self.spec, **{field: value})]
                self.sample()

    def test_duplicate_unconfirmed_or_missing_trade_minute_is_rejected(self):
        valid = self.trade[0]
        for candles in ([], [valid, valid], [valid[:-1]+["0"]]):
            with self.subTest(candles=candles), self.assertRaises(ValueError):
                self.trade = candles
                self.sample()

    def test_forward_spec_requires_live_instrument_and_current_schedule(self):
        self.instrument[0]["state"] = "live"
        terms = data.forward_terms("ETH", self.as_of)
        self.assertEqual(terms["instrument"], self.spec)
        self.assertEqual(terms["instrumentAsOf"], self.as_of)
        self.assertEqual(terms["nextFundingTime"], self.t + 480*self.minute)
        self.assertEqual(terms["fundingInterval"], 480*self.minute)
        with self.assertRaises(ValueError):
            data.forward_terms("ETH", self.as_of + 31_000)
        self.instrument[0]["state"] = "suspend"
        with self.assertRaises(ValueError):
            data.forward_terms("ETH", self.as_of)

    def test_invalid_schedule_never_falls_back_to_a_fixed_interval(self):
        self.instrument[0]["state"] = "live"
        valid, = self.schedule
        for changes in (dict(instId="BTC-USDT-SWAP"), dict(fundingTime=str(self.as_of)),
                        dict(nextFundingTime=valid["fundingTime"]), dict(fundingTime=str(self.as_of+1))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.schedule = [dict(valid, **changes)]
                data.forward_terms("ETH", self.as_of)

    def test_forward_settlement_requires_actual_rate_and_exact_closed_mark(self):
        self.assertEqual(data.forward_settlement("ETH", self.t),
                         dict(fundingTime=self.t, realizedRate="-0.00001", markPrice="104.16"))
        self.mark[0][-1] = "0"
        with self.assertRaises(ValueError):
            data.forward_settlement("ETH", self.t)
        self.mark[0][-1] = "1"
        valid, = self.rate
        for changes in (dict(realizedRate=""), dict(fundingTime=str(self.t - self.minute)),
                        dict(instId="BTC-USDT-SWAP")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.rate = [dict(valid, **changes)]
                data.forward_settlement("ETH", self.t)
