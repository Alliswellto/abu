"""Boundaries for the post-selloff recovery candidate, without exchange access."""
import unittest

from abupy_ui.crypto.shock_entry import FIVE, events


def history():
    rows = [dict(t=i*FIVE, end=(i+1)*FIVE, o=100, h=101, l=99, c=100, closed=True) for i in range(4)]
    rows[-1].update(l=97, c=98)
    return rows


def observe(rows, atr=1.5):
    fast = [{"time": b["end"], "atr": atr} for b in rows]
    return events({"BTC": {}, "ETH": {}}, {"BTC": rows}, {"BTC": fast}, {})


class ShockEntryTest(unittest.TestCase):
    def test_inclusive_drop_and_bottom_quartile_arm_next_window_only(self):
        rows = history()
        self.assertFalse(observe(rows[:3])["BTC"])
        result = observe(rows)
        event, = result["BTC"]
        self.assertEqual(result["ETH"], [])
        self.assertEqual(event["direction"], "long")
        self.assertEqual((event["t"], event["time"], event["validUntil"]), (3*FIVE, 4*FIVE, 5*FIVE))
        self.assertEqual((event["atr"], event["price"]), (1.5, 98))
        self.assertAlmostEqual(event["level"], 98.098)
        self.assertTrue(event["reasons"])

    def test_not_enough_drop_or_rejection_of_bottom_quartile(self):
        for change in (dict(c=98.01, h=102), dict(l=96.99), dict(o=98, h=98, l=98, c=98),
                       dict(c=103, h=104)):
            rows = history()
            rows[-1].update(change)
            with self.subTest(change=change):
                self.assertFalse(observe(rows)["BTC"])
        for missing in (0, None):
            self.assertFalse(observe(history(), missing)["BTC"])
        self.assertEqual(events({"ETH": {}}, {}, {}, {}), {"ETH": []})

    def test_rolling_three_bar_reference_and_future_unchanged(self):
        rows = history()
        rows[1]["c"] = 99
        before = observe(rows)["BTC"]
        self.assertEqual(len(before), 1)
        future = dict(rows[-1], t=4*FIVE, end=5*FIVE, h=130, l=97, c=98)
        # 98 versus 99 on the later window must not qualify for another setup.
        self.assertEqual(observe(rows+[future])["BTC"], before)
        future.update(h=101, l=89, c=90)
        after = observe(rows+[future])["BTC"]
        self.assertEqual(after[:-1], before)
        self.assertEqual(after[-1]["time"], 5*FIVE)

    def test_unclosed_gapped_and_misaligned_features_rejected(self):
        rows = history()
        for invalid in (rows[:1]+rows[2:], rows[:-1]+[dict(rows[-1], closed=False)],
                        rows[:-1]+[dict(rows[-1], end=4*FIVE+1)]):
            with self.assertRaises(ValueError):
                observe(invalid)
        for indicators in ([], [dict(time=0, atr=1)]*len(rows)):
            with self.assertRaises(ValueError):
                events({"BTC": {}}, {"BTC": rows}, {"BTC": indicators}, {})
