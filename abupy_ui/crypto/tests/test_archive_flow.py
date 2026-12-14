"""Optional buy-side base quantity and trade count from Binance's USD-M CSV."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from abupy_ui.crypto import binance_archive as archive
from abupy_ui.crypto.tests.test_binance_archive import local_zip


class ArchiveFlowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cache = Path(folder.name)
        self.args = cache, "BTC", 2025, 1
        self.klines = cache / "BTCUSDT-1m-2025-01.zip"
        self.start, _ = archive._month(*self.args[1:])
        limits = self.start, self.start + archive.EIGHT_HOURS
        month = patch.object(archive, "_month", return_value=limits)
        month.start()
        self.addCleanup(month.stop)
        local_zip(cache / "BTCUSDT-fundingRate-2025-01.zip", [archive.RATES, f"{self.start+1},8,0.0001"])

    def minute(self, i, count="52", buy="1.25", volume="4.0"):
        t = self.start + i * archive.MINUTE
        return f"{t},100,101,99,100,{volume},{t+59999},400,{count},{buy},125,0"

    def test_flow_is_opt_in_and_keeps_quote_volume_separate(self):
        rows = [self.minute(i) for i in range(480)]
        rows[1] = self.minute(1, count="0", buy="0", volume="0")
        rows[2] = self.minute(2, count="1", buy="4.0")
        rows[3] = self.minute(3, count="1", buy="0")
        local_zip(self.klines, [archive.KLINES] + rows)
        base = archive.load_month(*self.args)
        self.assertEqual(base, archive.load_month(*self.args, flow=False))
        extra = archive.load_month(*self.args, flow=True)
        self.assertEqual([(b["count"], b["buy"]) for b in extra["bars"][:4]],
                         [(52, 1.25), (0, 0), (1, 4), (1, 0)])
        for bar in extra["bars"]:
            self.assertIs(type(bar.pop("count")), int)
            self.assertIs(type(bar.pop("buy")), float)
        self.assertEqual(extra, base)

    def test_count_must_be_integral_nonnegative_and_consistent_with_volume(self):
        for count in ("-1", "1.1", "1.0", "1e2", " ", "NaN", "inf", "", "0"):
            local_zip(self.klines, [archive.KLINES, self.minute(0, count=count)])
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "成交笔数"):
                archive.load_month(*self.args, flow=True)
        local_zip(self.klines, [archive.KLINES, self.minute(0, volume="0", buy="0")])
        with self.assertRaisesRegex(ValueError, "成交笔数"):
            archive.load_month(*self.args, flow=True)

    def test_buy_volume_bounded_before_float_rounding(self):
        for buy in ("", "NaN", "inf", "-1e-12", "0_1", "1e-400", "4.00000000000000000001", "125"):
            local_zip(self.klines, [archive.KLINES, self.minute(0, buy=buy)])
            with self.subTest(buy=buy), self.assertRaisesRegex(ValueError, "主动买入量"):
                archive.load_month(*self.args, flow=True)

    def test_flag_must_be_boolean(self):
        for flag in (0, 1, "false", None):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                archive.load_month(*self.args, flow=flag)
