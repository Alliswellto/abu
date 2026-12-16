"""Offline fixtures for Binance USD-M daily open interest."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from abupy_ui.crypto import oi_archive as archive
from abupy_ui.crypto.tests.test_binance_archive import local_zip


def row(clock="00:00:00", qty="91.123", value="8231124", day="2025-01-01", pair="BTCUSDT"):
    return f"{day} {clock},{pair},{qty},{value},1.2,1.3,1.4,1.5"


class OpenInterestArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.path = self.cache / "BTCUSDT-metrics-2025-01-01.zip"
        self.start = 1735689600000
        self.end = self.start + archive.DAY
        self.args = self.cache, "BTC", self.start, self.end

    def test_utc_order_base_units_partial_window_and_hashes(self):
        digest = local_zip(self.path, [archive.COLUMNS, row("00:15:00"), row("00:10:00", "1.23e3"),
                                       row(), row("00:05:00")])
        hashes = {}
        first = self.start + archive.FIVE
        with patch.object(archive, "_read", side_effect=AssertionError("network call")):
            result = archive.load_period(self.cache, "BTC", self.start + 1, first + 2 * archive.FIVE,
                                         hashes=hashes)
        self.assertEqual(list(result.items()), [(first, 91.123), (first + archive.FIVE, 1230.)])
        self.assertEqual(hashes, {self.path.name: digest})

    def test_duplicate_exception_requires_exact_pair_and_affected_date(self):
        path = self.cache / "BTCUSDT-metrics-2021-05-21.zip"
        record = row("00:35:00", day="2021-05-21")
        start = archive._REPEAT_END
        local_zip(path, [archive.COLUMNS, record, record])
        self.assertEqual(archive.load_period(self.cache, "BTC", start, start+archive.FIVE), {start: 91.123})
        for rows in ([record]*3, [record, record.replace("1.2,", "1.3,")],
                     [record.replace("00:35:00", "00:40:00")]*2):
            local_zip(path, [archive.COLUMNS, *rows])
            with self.assertRaisesRegex(ValueError, "重复"):
                archive.load_period(self.cache, "BTC", start, start+archive.FIVE)

    def test_no_gap_fills_or_zero_open_interest(self):
        local_zip(self.path, [archive.COLUMNS, row(), row("00:05:00", "0E-16", "0E-16"),
                              row("00:15:00", value="0E-16"), row("23:55:00")])
        other = self.cache / "BTCUSDT-metrics-2025-01-03.zip"
        local_zip(other, [archive.COLUMNS, row(day="2025-01-03")])
        result = archive.load_period(self.cache, "BTC", self.start, self.end + 2 * archive.DAY)
        self.assertEqual(list(result), [self.start, self.end - archive.FIVE, self.end + archive.DAY])
        self.assertEqual(archive.load_period(self.cache, "ETH", self.start, self.end), {})

    def test_bad_metadata_or_measurement_fails_closed(self):
        for invalid in (row("00:01:00"), row("00:00:01"), row("00:00:00Z"), row("24:00:00"),
                        row(day="2025-01-02"), row(pair="ETHUSDT"), row(qty="-1"), row(qty="NaN"),
                        row(qty="1e999"), row(qty="1e-400"), row(qty=""), row(value="Inf"), row(qty="1_000")):
            local_zip(self.path, [archive.COLUMNS, invalid])
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                archive.load_period(*self.args)
        local_zip(self.path, [archive.COLUMNS, row(qty="0"), row()])
        with self.assertRaisesRegex(ValueError, "重复"):
            archive.load_period(*self.args)

    def test_present_zip_requires_matching_checksum_and_correct_schema(self):
        local_zip(self.path, [archive.COLUMNS, row()])
        self.path.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.load_period(*self.args)
        local_zip(self.path, [archive.COLUMNS.replace("sum_open_interest,", "quote,"), row()])
        with self.assertRaisesRegex(ValueError, "列名"):
            archive.load_period(*self.args)
        self.path.with_suffix(".zip.CHECKSUM").unlink()
        with self.assertRaises(FileNotFoundError):
            archive.load_period(*self.args)

    def test_only_explicit_download_fetches_verified_files(self):
        local_zip(self.path, [archive.COLUMNS, row()])
        dest = self.cache / "new"
        args = ["--cache-dir", str(dest), "--start", "2025-01-01", "--end", "2025-01-03",
                "--symbols", "BTC"]

        def fetch(url, limit):
            self.assertTrue(url.startswith("https://data.binance.vision/data/futures/um/daily/metrics/BTCUSDT/"))
            path = self.cache / url.rsplit("/", 1)[-1]
            if not path.is_file():
                raise HTTPError(url, 404, "missing", {}, None)
            return path.read_bytes()

        output = io.StringIO()
        with patch.object(archive, "_read", side_effect=fetch) as read, redirect_stdout(output):
            archive.main(args)
            self.assertEqual(read.call_count, 3)
            archive.main(args + ["--verify-only"])
            self.assertEqual(read.call_count, 3)
            archive._download(dest, "BTC", self.start)
            self.assertEqual(read.call_count, 3)
        self.assertIn("日档 1/2", output.getvalue())
        self.assertIn("缺测 575", output.getvalue())
        self.assertEqual(archive.load_period(dest, *self.args[1:]), {self.start: 91.123})

    def test_corrupt_download_never_cached(self):
        checksum = f"{'0' * 64}  {self.path.name}".encode("ascii")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive._download(self.cache, "BTC", self.start,
                              lambda url, limit: checksum if url.endswith(".CHECKSUM") else b"bad")
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.with_suffix(".zip.CHECKSUM").exists())

    def test_input_validation(self):
        for args in (("SOL", 0, 1), ("../ETH", 0, 1), ("BTC", 0, True), ("BTC", -1, 1),
                     ("BTC", 2, 2), ("BTC", 1, 0), ("BTC", 1, 10**22)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                archive.load_period(self.cache, *args)
