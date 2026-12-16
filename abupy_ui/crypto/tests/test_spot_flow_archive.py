"""Offline fixtures for aligning public spot and USD-M trade volume."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from abupy_ui.crypto import binance_archive as archive
from abupy_ui.crypto import spot_flow_archive as flow
from abupy_ui.crypto.tests.test_binance_archive import local_zip


MINUTE = 60_000
DAY = 1440 * MINUTE


def bar(t, minutes=5, scale=1, close=102, volume=4, buy=1):
    return (f"{t*scale},100,110,90,{close},{volume},{(t+minutes*MINUTE)*scale-1},"
            f"{volume*100},{int(volume > 0)},{buy},{buy*100},0")


class SpotFlowArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.spot = Path(temp.name) / "spot"
        self.futures = Path(temp.name) / "perp"
        self.spot.mkdir()
        self.futures.mkdir()
        self.start, self.end = archive._month("BTC", 2024, 12)
        self.spot_file = self.spot / "BTCUSDT-5m-2024-12.zip"
        self.perp_file = self.futures / "BTCUSDT-1m-2024-12.zip"

    def load(self):
        return flow.load(self.spot, self.futures, "BTC", self.start, self.end)

    def test_aligns_across_unit_change_and_requires_five_complete_minutes(self):
        t = self.end - 5 * MINUTE
        local_zip(self.spot_file, [bar(self.start, volume=0, buy=0), bar(t)])
        local_zip(self.perp_file, [archive.KLINES] + [
            bar(t + i*MINUTE, 1, close=100+i, volume=i+1, buy=i) for i in range(5)])
        local_zip(self.spot / "BTCUSDT-5m-2025-01.zip", [bar(self.end, scale=1000, close=99)])
        local_zip(self.futures / "BTCUSDT-1m-2025-01.zip", [archive.KLINES] + [
            bar(self.end + i*MINUTE, 1, volume=0, buy=0) for i in range(10) if i != 2])
        with patch.object(archive, "urlopen", side_effect=AssertionError("Unexpected network call")):
            spot, perp = flow.load(self.spot, self.futures, "BTC", self.start, self.end + 31*DAY)
        self.assertEqual(spot.shape, (3, 62*288))
        self.assertEqual(spot.shape, perp.shape)
        i = 31*288
        np.testing.assert_array_equal(spot[:, 0], [102, 0, 0])
        np.testing.assert_array_equal(spot[:, i-1:i+1], [[102, 99], [4, 4], [1, 1]])
        np.testing.assert_array_equal(perp[:, i-1], [104, 15, 10])
        self.assertTrue(np.isnan(perp[:, i]).all())
        np.testing.assert_array_equal(perp[:, i+1], [102, 0, 0])
        self.assertTrue(np.isnan(spot[:, 1:i-1]).all())
        self.assertTrue(np.isnan(perp[:, :i-1]).all())

    def test_legacy_and_partial_last_month_use_utc_grid_and_exclusive_end(self):
        t, end = archive._month("ETH", 2021, 1)
        local_zip(self.futures / "ETHUSDT-1m-2021-01.zip", [bar(t+i*MINUTE, 1) for i in range(5)])
        spot, perp = flow.load(self.spot, self.futures, "ETH", t, end)
        np.testing.assert_array_equal(perp[:, 0], [102, 20, 5])
        self.assertTrue(np.isnan(spot).all())
        t, _ = archive._month("ETH", 2026, 12)
        local_zip(self.spot / "ETHUSDT-5m-2026-12-02.zip", [bar(t+DAY, scale=1000)])
        local_zip(self.futures / "ETHUSDT-1m-2026-12-02.zip", [archive.KLINES] + [
            bar(t+DAY+i*MINUTE, 1) for i in range(5)])
        spot, perp = flow.load(self.spot, self.futures, "ETH", t, t+2*DAY)
        self.assertEqual(spot.shape, (3, 576))
        np.testing.assert_array_equal(np.flatnonzero(np.isfinite(spot[0])), [288])
        np.testing.assert_array_equal(perp[:, 288], [102, 20, 5])

    def test_known_truncated_spot_bars_are_missing_while_new_bad_times_fail(self):
        start, end = archive._month("BTC", 2020, 12)
        path = self.spot / "BTCUSDT-5m-2020-12.zip"
        t = 1608559500000
        i = (t - start) // 300000
        short = bar(t, volume=0, buy=0).replace(str(t+299999), "1608558440521")
        local_zip(path, [short, bar(t+300000)])
        spot, _ = flow.load(self.spot, self.futures, "BTC", start, end)
        self.assertTrue(np.isnan(spot[:, i]).all())
        np.testing.assert_array_equal(spot[:, i+1], [102, 4, 1])
        local_zip(path, [short.replace("1608558440521", "1608558440522")])
        with self.assertRaises(ValueError):
            flow.load(self.spot, self.futures, "BTC", start, end)

    def test_rejects_bad_checksum_or_member_on_either_market(self):
        for path, rows in [(self.spot_file, [bar(self.start)]),
                           (self.perp_file, [archive.KLINES, bar(self.start, 1)])]:
            local_zip(path, rows, member="other.csv")
            with self.assertRaises(ValueError):
                self.load()
            local_zip(path, rows)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.load()
            local_zip(path, rows)

    def test_rejects_duplicates_invalid_bar_fields_and_mismatched_units(self):
        t = self.start
        a = bar(t)
        bad = [[a, a], [bar(t+300000), a], [bar(t+1)], [bar(self.end)], [bar(t, 1)],
               [bar(t, scale=1000)], [bar(t, close=111)], [a[:-2]], [archive.KLINES],
               ["wrong,header", a], [a.replace(",100,", ",nan,")], [bar(t, buy=5)],
               [bar(t, buy=-1)], [a.replace(",400,1,", ",400,0,")],
               [a.replace(",400,1,", ",400,1.5,")], [a.replace(",1,100,", ",4.00000000000000001,100,")],
               [a.replace(",400,", ",-1,")], [a.replace(",1,100,", ",1,500,")]]
        for rows in bad:
            local_zip(self.spot_file, rows)
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.load()
        local_zip(self.spot_file, [a])
        local_zip(self.perp_file, [archive.KLINES, bar(t, 1, buy=7)])
        with self.assertRaises(ValueError):
            self.load()
        local_zip(self.perp_file, [archive.KLINES, bar(t, 1)])
        local_zip(self.spot / "BTCUSDT-5m-2025-01-01.zip", [bar(self.end)])
        with self.assertRaises(ValueError):
            flow.load(self.spot, self.futures, "BTC", self.end, self.end+DAY)

    def test_validates_period_and_symbol_before_access(self):
        for args in [("../BTC", self.start, self.end), ("ETH", self.start+DAY, self.end),
                     ("BTC", self.end, self.end), ("BTC", self.start, self.end-1),
                     ("BTC", float(self.start), self.end)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                flow.load(self.spot, self.futures, *args)

    def test_cli_verifies_offline_by_default_and_only_downloads_checked_spot_archives(self):
        local_zip(self.spot_file, [bar(self.start)])
        args = ["--cache-dir", str(self.spot), "--symbols", "BTC", "--start", "2024-12-01",
                "--end", "2025-01-01"]
        with patch.object(archive, "urlopen", side_effect=AssertionError("Unexpected network call")):
            flow.main(args)
        sample = self.spot_file.read_bytes()
        checksum = self.spot_file.with_suffix(".zip.CHECKSUM").read_bytes()
        self.spot_file.unlink()
        self.spot_file.with_suffix(".zip.CHECKSUM").unlink()
        url = "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/5m/" + self.spot_file.name
        with patch.object(archive, "_read", side_effect=lambda u, size: {url: b"bad", url+".CHECKSUM": checksum}[u]):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                flow.main(args + ["--download"])
        self.assertFalse(self.spot_file.exists())
        with patch.object(archive, "_read", side_effect=lambda u, size: {url: sample, url+".CHECKSUM": checksum}[u]):
            flow.main(args + ["--download"])
        np.testing.assert_array_equal(self.load()[0][:, 0], [102, 4, 1])
