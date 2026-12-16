"""Local Binance daily files and exact-response pins for the December study."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto import binance_archive, december_archive as dec
from abupy_ui.crypto.tests.test_binance_archive import local_zip


class DecemberArchiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.first = self.cache / "BTCUSDT-1m-2026-12-01.zip"
        self.rates = self.cache / "BTCUSDT-fundingRate-2026-12-01_2026-12-13.json"

    @staticmethod
    def minute(t):
        return f"{t},123.40,125,122,124,7.5,{t+59999},900,21,2.5,300,0"

    def fixtures(self):
        hashes = {}
        for i in range(13):
            start = dec.START + i * dec.DAY
            path = self.cache / f"BTCUSDT-1m-2026-12-{i+1:02d}.zip"
            rows = [self.minute(t) for t in range(start, start + dec.DAY, dec.MINUTE)]
            hashes[path.name] = local_zip(path, [binance_archive.KLINES] + rows)
        rows = [dict(symbol="BTCUSDT", fundingTime=t+7, fundingRate="-1.23E-6", markPrice="125.01")
                for t in range(dec.START, dec.END, dec.EIGHT_HOURS)]
        raw = json.dumps(rows).encode()
        self.rates.write_bytes(raw)
        hashes[self.rates.name] = hashlib.sha256(raw).hexdigest()
        return hashes

    def test_offline_full_window_includes_flow_and_monthly_mark_proxy(self):
        hashes = self.fixtures()
        with patch.dict(dec.FUNDING_SHA256, BTC=hashes[self.rates.name]), \
                patch.object(binance_archive, "_read", side_effect=AssertionError("network access")):
            sample = dec.load_december(self.cache, "BTC")
        self.assertEqual(sample["sha256"], hashes)
        self.assertEqual(sample["source"], "Binance")
        self.assertEqual(sample["instId"], "BTCUSDT")
        self.assertEqual(sample["symbol"], "BTC")
        self.assertEqual(sample["markPriceSource"], binance_archive.PRICE_SOURCE)
        self.assertEqual((sample["start"], sample["end"]), (1796083200000, 1797206400000))
        self.assertEqual(len(sample["bars"]), 18720)
        self.assertEqual(sample["bars"][0]["t"], dec.START)
        self.assertEqual(sample["bars"][-1]["end"], dec.END)
        self.assertEqual((sample["bars"][-1]["buy"], sample["bars"][-1]["count"]), (2.5, 21))
        self.assertEqual(len(sample["funding"]), 39)
        self.assertEqual(sample["funding"][0], dict(fundingTime=dec.START, realizedRate="-1.23E-6",
                                                   markPrice="123.40"))
        self.assertEqual(sample["funding"][-1]["fundingTime"], dec.END - dec.EIGHT_HOURS)

    def test_daily_integrity_includes_minute_boundaries_and_flow(self):
        first = self.minute(dec.START)
        for rows in ([first], [first, first], [self.minute(dec.START + dec.MINUTE)],
                     [first.replace(str(dec.START+59999), str(dec.START+60000))],
                     [first.replace(",2.5,", ",8,")]):
            local_zip(self.first, [binance_archive.KLINES] + rows)
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                dec.load_december(self.cache, "BTC")
        self.first.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            dec.load_december(self.cache, "BTC")
        with self.assertRaises(ValueError):
            dec.load_december(self.cache, "../BTC")

    def test_rejects_unpinned_json_and_invalid_settlements(self):
        rows = [dict(symbol="BTCUSDT", fundingTime=t, fundingRate="0.0001")
                for t in range(dec.START, dec.END, dec.EIGHT_HOURS)]
        self.rates.write_bytes(json.dumps(rows).encode())
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            list(dec._rates(self.cache, "BTC", {}))
        invalid = [rows[:-1], [rows[1]] + rows[1:]]
        for fields in (dict(symbol="ETHUSDT"), dict(fundingTime=dec.START + dec.MINUTE),
                       dict(fundingRate="NaN"), dict(fundingRate=""), dict(fundingRate=None)):
            invalid.append([dict(rows[0], **fields)] + rows[1:])
        for sample in invalid:
            raw = json.dumps(sample).encode()
            self.rates.write_bytes(raw)
            with patch.dict(dec.FUNDING_SHA256, BTC=hashlib.sha256(raw).hexdigest()), self.assertRaises(ValueError):
                list(dec._rates(self.cache, "BTC", {}))

    def test_explicit_cli_download_and_offline_verification(self):
        hashes = self.fixtures()
        destination = self.cache / "destination"
        args = ["--cache-dir", str(destination), "--symbols", "BTC"]
        funding_url = ("https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT"
                       "&startTime=1796083200000&endTime=1797206399999&limit=100")
        daily = "https://data.binance.vision/data/futures/um/daily/klines/BTCUSDT/1m/"

        def fetch(url, limit):
            if url == funding_url:
                return self.rates.read_bytes()
            self.assertTrue(url.startswith(daily))
            return (self.cache / url[len(daily):]).read_bytes()

        with patch.dict(dec.FUNDING_SHA256, BTC=hashes[self.rates.name]), \
                patch.object(binance_archive, "_read", side_effect=fetch) as read, redirect_stdout(io.StringIO()):
            dec.main(args)
            self.assertEqual(read.call_count, 27)
            dec.main(args + ["--verify-only"])
            self.assertEqual(read.call_count, 27)
            self.assertEqual(dec.load_december(destination, "BTC")["sha256"], hashes)

    def test_changed_api_response_never_cached(self):
        with patch.object(binance_archive, "_read", return_value=b"[]"), self.assertRaisesRegex(ValueError, "SHA-256"):
            dec.main(["--cache-dir", str(self.cache), "--symbols", "BTC"])
        self.assertFalse(self.rates.exists())
