import unittest
from datetime import date

from abupy_ui.crypto.evaluate_week import aggregate_five, summarize, validate_minutes, window


class WeeklyEvaluationTests(unittest.TestCase):
    def test_end_is_exclusive_and_each_utc_day_has_1440_minutes(self):
        warmup, start, end = window(date(2026,12,14))
        self.assertEqual((warmup, start, end), (1796587200000,1796601600000,1797206400000))

    def bars(self):
        start = 1800000000000
        return [dict(t=start+i*60000,end=start+(i+1)*60000,o=10+i,h=15+i,
                     l=8+i,c=12+i,v=i+1,closed=True) for i in range(5)]

    def test_sort_and_aggregate_native_ohlcv_on_utc_boundaries(self):
        bars = self.bars()
        checked = validate_minutes(bars[::-1], bars[0]["t"],bars[-1]["end"])
        self.assertEqual(aggregate_five(checked), [dict(t=1800000000000,end=1800000300000,
                                                        o=10,h=19,l=8,c=16,v=15,closed=True)])

    def test_reject_missing_duplicate_unconfirmed_and_wrong_boundaries(self):
        b=self.bars()
        for rows in [b[1:], b[:-1]+[b[-2]], b[:-1]+[dict(b[-1],closed=False)],
                     b[:-1]+[dict(b[-1],end=b[-1]["t"]+1)]]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                validate_minutes(rows,b[0]["t"],b[-1]["end"])

    def test_no_trades_has_undefined_win_rate_and_zero_cost(self):
        warmup, _, end = window(date(2026,12,14))
        bars = [dict(t=t,end=t+60000,o=100,h=100,l=100,c=100,v=1,closed=True)
                for t in range(warmup,end,60000)]
        report=summarize(date(2026,12,14),bars)
        self.assertIn("700.00", report)
        self.assertIn("—（0/0）", report)
        self.assertIn("10,080", report)
