"""Offline fixtures for Binance USD-M one-minute mark price archives."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from abupy_ui.crypto import binance_archive as archive
from abupy_ui.crypto.mark_archive import load_marks
from abupy_ui.crypto.tests.test_binance_archive import local_zip


DAY = 1440 * archive.MINUTE


def minute(t, ohlc="101.25,103,100,102"):
    return f"{t},{ohlc},0,{t+59999},0,60,0,0,0"


class MarkArchiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.folder = self.cache / "markPriceKlines"
        self.folder.mkdir()
        self.month = self.folder / "BTCUSDT-1m-2024-02.zip"
        self.day = self.folder / "BTCUSDT-1m-2024-02-29.zip"
        self.start, self.end = archive._month("BTC", 2024, 2)

    def test_merges_checked_days_across_months_without_filling_gaps(self):
        t = self.end - DAY
        local_zip(self.month, [archive.KLINES, minute(self.start), minute(t), minute(t + 120000)])
        local_zip(self.day, [archive.KLINES, minute(t), minute(t + 60000, "102,104,100,103")])
        march = self.folder / "BTCUSDT-1m-2024-03-01.zip"
        local_zip(march, [archive.KLINES, minute(self.end), minute(self.end + DAY - 60000)])
        with patch.object(archive, "urlopen", side_effect=AssertionError("Unexpected network call")):
            result = load_marks(self.cache, "BTC", t, self.end + DAY)
        self.assertEqual(result.shape, (4, 2880))
        np.testing.assert_array_equal(result[:, 0], [101.25, 103, 100, 102])
        np.testing.assert_array_equal(result[:, 1], [102, 104, 100, 103])
        np.testing.assert_array_equal(np.where(np.isfinite(result[0]))[0], [0, 1, 2, 1440, 2879])
        self.assertTrue(np.isnan(result[:, 3:1440]).all())

    def test_accepts_headerless_legacy_bars_from_the_first_minute(self):
        for year in (2020, 2021, 2022):
            start, _ = archive._month("ETH", year, 1)
            path = self.folder / f"ETHUSDT-1m-{year}-01.zip"
            local_zip(path, [minute(start)])
            result = load_marks(self.cache, "ETH", start, start + DAY)
            np.testing.assert_array_equal(result[:, 0], [101.25, 103, 100, 102])

    def test_legacy_missing_first_day_can_be_recovered_from_daily_archive(self):
        start, _ = archive._month("BTC", 2021, 7)
        local_zip(self.folder / "BTCUSDT-1m-2021-07.zip", [minute(start + DAY)])
        local_zip(self.folder / "BTCUSDT-1m-2021-07-01.zip", [minute(start)])
        result = load_marks(self.cache, "BTC", start, start + 2 * DAY)
        np.testing.assert_array_equal(np.where(np.isfinite(result[0]))[0], [0, 1440])

    def test_disagreement_or_tampering_never_silently_falls_back(self):
        t = self.end - DAY
        local_zip(self.month, [archive.KLINES, minute(t)])
        local_zip(self.day, [archive.KLINES, minute(t, "101,103,100,102")])
        with self.assertRaisesRegex(ValueError, "冲突"):
            load_marks(self.cache, "BTC", t, self.end)
        self.day.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            load_marks(self.cache, "BTC", t, self.end)
        self.month.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            load_marks(self.cache, "BTC", t, self.end)

    def test_rejects_bad_structure_minutes_and_prices(self):
        t = self.start
        first = minute(t)
        bad = [[first, first], [minute(t + 60000), first], [minute(t + 1)], [minute(self.end)],
               [first.replace(str(t + 59999), str(t + 60000))], [minute(t, "101,102,0,101")],
               [minute(t, "101,102,100,103")], [minute(t, "NaN,102,100,101")], [first[:-2]], []]
        for rows in bad:
            local_zip(self.month, [archive.KLINES] + rows)
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                load_marks(self.cache, "BTC", self.start, self.end)
        local_zip(self.month, [archive.KLINES, first], member="other.csv")
        with self.assertRaises(ValueError):
            load_marks(self.cache, "BTC", self.start, self.end)

    def test_rejects_unknown_symbol_and_misaligned_dates(self):
        a, b = self.start, self.end
        for args in (("../BTC", a, b), ("BTC", a, a), ("BTC", b, a), ("BTC", a + 60000, b),
                     ("BTC", a, b - 1), ("BTC", float(a), b)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                load_marks(self.cache, *args)
