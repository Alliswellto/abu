import unittest
from unittest.mock import patch
from abupy_ui.crypto import native_factors as f


def frame(**changes):
    row = dict(time=200*f.PERIOD, breakLong=True, breakShort=False, maCrossLong=False,
               maCrossShort=False, maFast=104, maSlow=101, macdHist=1, macdDif=1, macdDea=0.5,
               rsi=66, atr=2)
    return {**row, **changes}


class FactorRules(unittest.TestCase):
    def test_signs_and_confirmations(self):
        p = f.candidate(frame(), 105)
        self.assertTrue(p["confirmed"])
        self.assertEqual(p["features"], [2/105, 1.5, .5, 16])
        self.assertEqual(p["direction"], "long")
        self.assertEqual(p["t"], p["time"]-f.FIVE)
        mirror = frame(breakLong=False, breakShort=True, maFast=98, macdHist=-1, rsi=34)
        self.assertEqual(f.candidate(mirror, 105)["features"], p["features"])
        for key, value in (("maFast",101), ("rsi",75), ("macdHist",0)):
            event = f.candidate(frame(**{key:value}), 105)
            self.assertFalse(event["confirmed"])
            self.assertTrue(event["blocks"])
        self.assertFalse(f.candidate(frame(breakShort=True), 105))
        self.assertFalse(f.candidate(frame(atr=None), 105))
        self.assertEqual(f.candidate(frame(maCrossLong=True),105)["score"], 2)

    def test_training_uses_only_completed_prior_windows(self):
        row = f.candidate(frame(), 105)
        end = row["time"]
        trade = dict(symbol="BTC", entryTime=end-1, exitTime=end, exitReason="stop", netPnl=-1)
        signal = dict(row, time=end-1)
        rows = f.training_rows({"BTC":[signal]},[trade,dict(trade,exitReason="window_end")])
        self.assertEqual(len(rows), 1)
        with self.assertRaises(ValueError):
            f.judge(rows, [row], end-1, "/unused")
        self.assertFalse(f.judge(rows,[row],end,"/unused")["enabled"])

    def test_veto_changes_candidates_without_using_outcomes(self):
        point = f.candidate(frame(),105)
        t = point["time"]
        history = [dict(features=point["features"], win=i%2, exitTime=t-10) for i in range(36)]
        answer = dict(results={"panel":dict(veto=[2], clusters=[2,0], training=[])})
        with patch.object(f, "legacy_job", return_value=answer) as job:
            result = f.judge(history,[point,dict(point,time=t+1)],t,"/unused")
            self.assertEqual(result["blocked"], [True,False])
            payload = job.call_args.args[1]["panel"]
            self.assertEqual(set(payload), {"trainLabels","trainFeatures","testFeatures"})
            self.assertEqual(len(payload["trainLabels"]),36)


class FactorChart(unittest.TestCase):
    key = ("BTC", "okx", "perp", "30m")

    def setUp(self):
        import json
        start = json.loads(f.frozen_training())["asOf"]
        self.bars = [dict(t=start+i*f.PERIOD, end=start+(i+1)*f.PERIOD, c=105, closed=i < 37)
                     for i in range(38)]
        f._observations.cache_clear()
        self.addCleanup(f._observations.cache_clear)

    def test_native_is_not_a_fallback_or_an_account_strategy(self):
        with patch.object(f, "original") as worker, patch.dict(f.os.environ, {"ABU_LEGACY_PYTHON": ""}):
            self.assertFalse(f.chart(self.bars, self.key)["native"]["available"])
            for key in (("BTC","binance","perp","30m"), ("ETH","okx","perp","5m"),
                        ("BTC","okx","spot","30m"), ("SOL","okx","perp","30m")):
                self.assertFalse(f.chart(self.bars, key)["native"]["inScope"])
            worker.assert_not_called()

    def test_closed_only_markers_reasons_and_cache(self):
        rows = [frame(time=b["end"]) for b in self.bars[:-1]]
        rows[-2]["rsi"] = 80
        result = dict(runtime={"abupy":"0.4.0"}, series={"chart":rows})
        ump = dict(blocked=[True,False], trained=158, enabled=True, clusters=[0,1],
                   training=[dict(cluster=0, count=10, losses=8),dict(cluster=1, count=10, losses=4)])
        with patch.object(f, "original", return_value=result) as worker, patch.object(f, "judge", return_value=ump) as gmm, \
             patch.dict(f.os.environ, {"ABU_LEGACY_PYTHON": "dummy"}):
            data = f.chart(self.bars, self.key)
            self.bars[-1]["c"] += 1000
            self.assertEqual(data, f.chart(self.bars, self.key))
            self.assertEqual(worker.call_count,1)
            self.assertEqual(worker.call_args.args[0]["chart"], self.bars[:-1])
            self.assertEqual(len(gmm.call_args.args[1]), 2)
        self.assertTrue(data["native"]["available"])
        self.assertEqual(len(data["native"]["ma"]), 37)
        self.assertIsNone(data["evaluation"])
        self.assertIsNone(data["latest"])
        self.assertEqual([p["t"] for p in data["signals"]], [self.bars[-2]["t"]])
        self.assertEqual(data["signals"][0]["type"], "watch")
        self.assertIn("4 笔未盈利", str(data["signals"][0]["reasons"]))
        self.assertIn("主裁否决",str(data["diagnostics"][0]["blockedReasons"]))
        self.assertIn("RSI",str(data["diagnostics"][1]["blockedReasons"]))

    def test_bad_training_or_failed_worker_is_unavailable(self):
        with patch.dict(f.os.environ, {"ABU_LEGACY_PYTHON":"dummy"}), self.assertLogs(f.LOG, level="WARNING"):
            with patch.object(f, "SNAPSHOT_HASH", "invalid"), patch.object(f,"original") as worker:
                self.assertFalse(f.chart(self.bars,self.key)["native"]["available"])
                worker.assert_not_called()
            with patch.object(f, "original", side_effect=f.subprocess.TimeoutExpired("dummy", 1)):
                self.assertFalse(f.chart(self.bars,self.key)["native"]["available"])
