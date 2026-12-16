"""Local fixtures for Binance's monthly ZIP and detached SHA-256 format."""
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from abupy_ui.crypto import binance_archive as archive


def local_zip(path, records, member=None):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        z.writestr(member or path.with_suffix(".csv").name, "\n".join(records) + "\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".zip.CHECKSUM").write_text(f"{digest}  {path.name}\n")
    return digest


class BinanceArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.args = (self.cache, "ETH", 2025, 2)
        self.klines = self.cache / "ETHUSDT-1m-2025-02.zip"
        self.rates = self.cache / "ETHUSDT-fundingRate-2025-02.zip"
        self.start, self.end = archive._month(*self.args[1:])

    def minute(self, t):
        return f"{t},100.00,101.00,99.50,100.50,5.9,{t+59999},590.0,33,4,400,0"

    def test_february_load_is_offline_and_preserves_rate_precision(self):
        bars = [self.minute(t) for t in range(self.start, self.end, archive.MINUTE)]
        rates = [f"{t+15},8,-2.7E-7" for t in range(self.start, self.end, archive.EIGHT_HOURS)]
        first = local_zip(self.klines, [archive.KLINES] + bars)
        second = local_zip(self.rates, [archive.RATES] + rates)
        with patch.object(archive, "urlopen", side_effect=AssertionError("Unexpected network call")):
            result = archive.load_month(*self.args)
        self.assertEqual(result["sha256"], {self.klines.name: first, self.rates.name: second})
        self.assertEqual(result["instId"], "ETHUSDT")
        self.assertEqual(result["symbol"], "ETH")
        self.assertEqual(result["source"], "Binance")
        self.assertEqual(len(result["bars"]), 28 * 1440)
        self.assertEqual(len(result["funding"]), 28 * 3)
        self.assertEqual(result["bars"][0], dict(t=self.start, end=self.start+60000,
                                                 o=100, h=101, l=99.5, c=100.5, v=5.9, closed=True))
        self.assertEqual(result["bars"][-1]["end"], self.end)
        self.assertEqual(result["funding"][0], dict(fundingTime=self.start, realizedRate="-2.7E-7", markPrice="100.00"))
        self.assertIn("approximate", result["markPriceSource"])

    def test_legacy_headerless_minutes_preserve_first_bar_funding_and_hashes(self):
        for args in (("BTC", 2021, 1), ("ETH", 2021, 12), ("BTC", 2020, 1), ("ETH", 2020, 12)):
            t = archive._month(*args)[0]
            klines, rates = (self.cache / Path(name).name for name in archive._files(*args))
            stop = t + archive.EIGHT_HOURS
            bars = [self.minute(i) for i in range(t, stop, archive.MINUTE)]
            hashes = {klines.name: local_zip(klines, bars),
                      rates.name: local_zip(rates, [archive.RATES, f"{t+5},8,0.0001"])}
            with self.subTest(args=args), patch.object(archive, "_month", return_value=(t, stop)):
                result = archive.load_month(self.cache, *args, flow=True)
                self.assertEqual(result["sha256"], hashes)
                self.assertEqual(result["bars"][0]["t"], t)
                self.assertEqual(len(result["bars"]), 480)
                self.assertEqual(result["bars"][0]["count"], 33)
                self.assertEqual(result["funding"][0]["markPrice"], "100.00")
                local_zip(rates, [f"{t+5},8,0.0001"])
                with self.assertRaisesRegex(ValueError, "列名"):
                    archive.load_month(self.cache, *args)
                klines.write_bytes(b"tampered")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    archive.load_month(self.cache, *args)

    def test_headerless_minutes_restricted_to_valid_legacy_first_row(self):
        for year in (2019, 2020, 2021, 2022):
            args = ("ETH", year, 1)
            t = archive._month(*args)[0]
            path = self.cache / Path(archive._files(*args)[0]).name
            first = self.minute(t)
            invalid = [first] if year not in (2020, 2021) else [
                self.minute(t + archive.MINUTE), first.rsplit(",", 1)[0],
                first.replace(",33,", ",count,"), first.replace(",590.0,", ",wrong,"),
                first.replace(str(t+59999), str(t+60000)),
            ]
            for record in invalid:
                local_zip(path, [record])
                with self.subTest(year=year, record=record), self.assertRaisesRegex(ValueError, "列名"):
                    archive.load_month(self.cache, *args)

    def test_cadence_and_rates_are_required(self):
        t = self.start
        second = t + archive.EIGHT_HOURS
        stop = second + archive.EIGHT_HOURS
        local_zip(self.klines, [archive.KLINES] + [self.minute(i) for i in range(t, stop, archive.MINUTE)])
        for values in ([], [f"{t},8,0.1"], [f"{t},8,0.1", f"{t+3},8,-0.1"],
                       [f"{t},4,0.1", f"{second},8,0.2"], [f"{t},8,0.1", f"{second+60000},8,0.2"],
                       [f"{t},8,NaN", f"{second},8,0.2"], [f"{t},8,0.1", f"{second},8,"]):
            local_zip(self.rates, [archive.RATES] + values)
            with self.subTest(values=values), patch.object(archive, "_month", return_value=(t, stop)):
                with self.assertRaises(ValueError):
                    archive.load_month(*self.args)

    def test_missing_duplicate_malformed_and_invalid_minutes(self):
        first = self.minute(self.start)
        for rows in ([archive.KLINES], [archive.KLINES, first], ["wrong", first],
                     [archive.KLINES, first, first], [archive.KLINES, self.minute(self.start + 60000)],
                     [archive.KLINES, first.replace("99.50", "200")],
                     [archive.KLINES, first.replace(str(self.start+59999), str(self.start+60000))]):
            local_zip(self.klines, rows)
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                archive.load_month(*self.args)

    def test_corrupt_archives_and_wrong_members_fail_before_parsing(self):
        digest = local_zip(self.klines, [archive.KLINES], member="../outside.csv")
        with self.assertRaisesRegex(ValueError, "文件结构"):
            archive.load_month(*self.args)
        self.klines.with_suffix(".zip.CHECKSUM").write_text(f"{digest}  {self.rates.name}")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.load_month(*self.args)
        local_zip(self.klines, [archive.KLINES])
        self.klines.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.load_month(*self.args)

    def test_download_only_uses_public_paths_and_reuses_verified_files(self):
        archives = {}
        for path, header in [(self.klines, archive.KLINES), (self.rates, archive.RATES)]:
            local_zip(path, [header])
            for f in (path, path.with_suffix(".zip.CHECKSUM")):
                archives[f.name] = f.read_bytes()

        def fetch(url, timeout):
            self.assertTrue(url.startswith(archive.BASE + "/"))
            return io.BytesIO(archives[url.rsplit("/", 1)[1]])

        dest = self.cache / "new"
        with patch.object(archive, "urlopen", side_effect=fetch) as download:
            archive.download_month(dest, "ETH", 2025, 2)
            self.assertEqual(download.call_count, 4)
            self.assertIn("/klines/ETHUSDT/1m/", download.call_args_list[0].args[0])
            self.assertIn("/fundingRate/ETHUSDT/", download.call_args_list[2].args[0])
            archive.download_month(dest, "ETH", 2025, 2)
            self.assertEqual(download.call_count, 6)
            (dest / self.klines.name).write_bytes(b"truncated")
            archive.download_month(dest, "ETH", 2025, 2)
            self.assertEqual(download.call_count, 9)
        for name, data in archives.items():
            self.assertEqual((dest / name).read_bytes(), data)

    def test_invalid_input_and_dates(self):
        for args in (("SOL", 2025, 1), ("../BTC", 2025, 1), ("BTC", 2025, 13), ("BTC", 2025, False)):
            with self.assertRaises(ValueError):
                archive.load_month(self.cache, *args)
        feb, mar = archive._month("BTC", 2024, 2)
        self.assertEqual((mar - feb) // archive.MINUTE, 29 * 1440)
        self.assertEqual(archive._month("BTC", 2025, 12)[1], archive._month("BTC", 2026, 1)[0])
