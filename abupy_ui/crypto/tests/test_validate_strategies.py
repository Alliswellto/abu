import unittest
from datetime import date
from unittest.mock import patch

from abupy_ui.crypto.validate_strategies import MINUTE, PROFILES, WARMUP, bounds, period_results, select_candidates


class ValidationTests(unittest.TestCase):
    @staticmethod
    def metric(pnl, n, avg):
        return dict(pnl=pnl, shortMean=avg, maxDrawdownPct=10, byDirection={"short": {"tradeCount": n}})

    def test_no_candidate_when_winner_has_too_few_shorts_or_net_loss(self):
        rows = {"baseline": self.metric(90, 100, 1),
                "cost_breakout": self.metric(-10, 35, 0.3),
                "pullback": self.metric(80, 19, 2)}
        self.assertEqual(select_candidates({"1m": rows}), {"1m": None})
        rows["pullback"] = self.metric(80, 20, -0.1)
        self.assertIsNone(select_candidates({"1m": rows})["1m"])
        rows["pullback"] = self.metric(80, 20, 0.1)
        self.assertEqual(select_candidates({"1m": rows})["1m"], "pullback")

    def test_period_slices_and_warms_up_without_future_bars(self):
        _, start, _ = bounds(date(2026, 12, 7))
        end = start + 10 * MINUTE
        early = start - WARMUP * MINUTE
        bars = [dict(t=t, end=t+MINUTE, o=1, h=1, l=1, c=1, v=1, closed=True)
                for t in range(early - MINUTE, end + MINUTE, MINUTE)]
        with patch("abupy_ui.crypto.validate_strategies.analyze", return_value={"metrics": {}, "trades": []}) as replay:
            period_results(bars, start, end)
        self.assertEqual(replay.call_count, 2*len(PROFILES))
        for call in replay.call_args_list:
            sample = call.args[0]
            self.assertEqual((sample[0]["t"], sample[-1]["end"]), (early, end))
            self.assertEqual((call.kwargs["trade_after"], call.kwargs["now"]), (start, end))
            self.assertNotIn("state", call.kwargs)
