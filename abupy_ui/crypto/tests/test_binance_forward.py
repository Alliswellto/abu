"""Forward signals use only complete observed candles, including partial 15m groups."""
import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from abupy_ui.crypto import execution as ex
from abupy_ui.crypto.timing import FIVE, MINUTE


class ForwardSignalTests(unittest.TestCase):
    def test_latest_core_works_at_every_five_minute_boundary_without_future_data(self):
        from abupy_ui.crypto.binance_forward import latest_core
        for n in (600, 601, 602):
            c = np.full(n, 100.)
            c[-20:] = 104.
            volume = np.ones(n)
            volume[-20:] = 10.
            values = np.array([c + .1, c - .1, c, volume, c - 1, c])
            fast = np.repeat(np.array([[99.], [98.], [.2], [55.], [.1]]), n, axis=1)
            slow = np.repeat(np.array([[99.], [90.], [.2], [55.], [.1]]), n // 3, axis=1)
            raw = np.repeat(np.array([c, c + .1, c - .1, c, volume]), 5, axis=1)
            market = ex.Market(0, 0, n * FIVE + MINUTE,
                               {"BTC": ex.Coin(raw, raw[:4], {}, {})})
            book = latest_core(market, {"BTC": (values, fast, slow)}, n * FIVE)
            self.assertTrue(book["BTC"])
            self.assertTrue(all(e["time"] == n * FIVE and e["source"] == "core"
                                for e in book["BTC"]))
            self.assertTrue(all(np.isfinite(e["features"]).all() for e in book["BTC"]))
            self.assertEqual(values.shape[1], n)
            self.assertEqual(slow.shape[1], n // 3)

    def test_cached_specs_start_dashboard_without_requesting_banned_api(self):
        from abupy_ui.crypto.binance_forward import Runner
        specs = {s: dict(unit="1", ctVal="1", ctMult="1", tickSz=".01", lotSz=".001", minSz=".001")
                 for s in ("BTC", "ETH")}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "market-specs.json").write_text(json.dumps(specs))
            with patch("abupy_ui.crypto.binance_public.BinancePublicFeed") as feed, \
                    patch("abupy_ui.crypto.binance_forward.EnsembleSignals") as signals:
                feed.return_value.history.side_effect = AssertionError("Startup must not request banned API")
                feed.return_value.quote_snapshot.side_effect = AssertionError("Startup must not request banned API")
                signals.return_value.training_sha256 = "frozen"
                runner = Runner(root, root / "training.json", "unused")
                self.assertEqual(runner.snapshot()["equity"], 700)
                self.assertIsNone(runner.packet)
                self.assertEqual(runner.snapshot()["samplingSeconds"], 10)
                self.assertEqual(feed.call_args.kwargs["cooldown_path"], root / "api-cooldown.json")
                self.assertFalse(feed.return_value.history.called)
                self.assertFalse(feed.return_value.quote_snapshot.called)

    def test_runtime_keeps_only_current_plans_and_requires_forward_start(self):
        from abupy_ui.crypto.binance_forward import eligible_plans
        events = {"BTC": [dict(time=100, direction="long", decision={})],
                  "ETH": [dict(time=200, direction="short", decision={})]}
        self.assertEqual(eligible_plans(events, started_at=201, now=202), [])
        self.assertEqual(eligible_plans(events, started_at=0, now=400000), [])
        plan, = eligible_plans(events, started_at=150, now=210)
        self.assertEqual((plan["symbol"], plan["time"], plan["validUntil"]),
                         ("ETH", 200, 200 + FIVE))


if __name__ == "__main__":
    unittest.main()
