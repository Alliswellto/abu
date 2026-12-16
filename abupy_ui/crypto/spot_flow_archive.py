"""Align checksummed Binance spot and USD-M trade bars for offline flow studies.

Only the spot CLI's explicit --download flag accesses Binance public data.
Both returned matrices contain close, base volume and taker-buy base volume.
"""
import argparse
import re
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from . import binance_archive as archive

MINUTE = archive.MINUTE
FIVE = 5 * MINUTE
DAY = 1440 * MINUTE
EPOCH = date(1970, 1, 1)
MICROSECONDS_FROM = (date(2025, 1, 1) - EPOCH).days * DAY
BASE = "https://data.binance.vision/data/spot"
# Six incomplete candles in both public spot histories. Reject unexpected
# timestamps, but leave these exact (open, BTC close, ETH close) gaps as NaN.
_TRUNCATED = {
    1608559500000: (1608558440521, 1608558440528),
    1613014800000: (1613014854773, 1613014855829),
    1619323200000: (1619323258146, 1619323259271),
    1628819700000: (1628819999000, 1628819999000),
    1640321700000: (1640321994362, 1640321996158),
    1679661300000: (1679661581646, 1679661583061),
}
# Validate Binance fixed-point fields before float conversion loses digits.
_AMOUNT = rb"[0-9]+(?:\.[0-9]{1,8})?"
_ROW = re.compile(rb"[0-9]+," + (_AMOUNT + b",") * 5 + rb"[0-9]+," + _AMOUNT +
                  rb",[0-9]+," + (_AMOUNT + b",") * 2 + _AMOUNT + rb"\r?\n?")


def _periods(symbol, start, end):
    if (symbol not in archive.SYMBOLS or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= (date.max - EPOCH).days * DAY or start % DAY or end % DAY
            or datetime.fromtimestamp(start // 1000, timezone.utc).day != 1):
        raise ValueError("请选择 BTC 或 ETH，起点须为 UTC 月初，终点须为后续 UTC 零点。")
    while start < end:
        stamp = datetime.fromtimestamp(start // 1000, timezone.utc)
        _, after = archive._month(symbol, stamp.year, stamp.month)
        if after <= end:
            yield start, after, stamp.strftime("%Y-%m")
            start = after
        else:
            yield start, start + DAY, stamp.strftime("%Y-%m-%d")
            start += DAY


def _read(path, start, end, step):
    blob = path.read_bytes()
    digest = archive._digest(path.name, path.with_suffix(".zip.CHECKSUM").read_bytes())
    archive._verify(path.name, blob, digest)
    member = path.with_suffix(".csv").name
    with ZipFile(BytesIO(blob)) as z:
        if z.namelist() != [member] or z.getinfo(member).file_size > 32 * 1024 * 1024:
            raise ValueError(f"{path.name} 归档文件结构错误。")
        csv = BytesIO(z.read(member))
    header = csv.readline().decode("utf-8-sig").rstrip("\r\n")
    if header != archive.KLINES:
        csv.seek(0)
    first = csv.tell()
    if first == csv.getbuffer().nbytes or any(not _ROW.fullmatch(line) for line in csv):
        raise ValueError(f"{member} 为空或列格式无效。")
    csv.seek(first)
    rows = np.loadtxt(csv, delimiter=",", comments=None, ndmin=2)
    if not np.isfinite(rows).all():
        raise ValueError(f"{member} 包含非有限值。")
    # Since 2025 spot files use microseconds, including the inclusive close.
    scale = 1000 if step == FIVE and start >= MICROSECONDS_FROM else 1
    ts, o, h, low, close, volume, last, quote, count, buy, buy_quote, _ = rows.T
    if (ts[0] < start * scale or ts[-1] >= end * scale or np.any(ts % (step * scale))
            or np.any(np.diff(ts) <= 0)):
        raise ValueError(f"{member} 时间戳重复、错序或边界错误。")
    incomplete = last != ts + step * scale - 1
    for i in np.flatnonzero(incomplete):
        known = _TRUNCATED.get(int(ts[i]))
        if step != FIVE or not known or last[i] != known[archive.SYMBOLS.index(path.name[:3])]:
            raise ValueError(f"{member} 收盘时间不匹配。")
    if not np.all((low > 0) & (low <= o) & (low <= close) & (h >= o) & (h >= close)):
        raise ValueError(f"{member} OHLC 超出价格范围。")
    if not np.all((buy <= volume) & (buy_quote <= quote) & ((count == 0) == (volume == 0))):
        raise ValueError(f"{member} 成交量、主动买入量或成交笔数异常。")
    result = np.full((3, (end-start)//step), np.nan)
    positions = (ts.astype(np.int64)//scale - start)//step
    result[:, positions] = close, volume, buy
    result[:, positions[incomplete]] = np.nan
    return result


def load(spot_dir: Path, futures_dir: Path, symbol: str, start: int, end: int):
    """Return spot and perpetual (3, n) arrays for UTC [start, end) in ms.

    Full months use monthly archives, a partial last month uses daily ones.
    Each column begins at start + i*300000. Missing files or bars leave NaNs.
    """
    periods = list(_periods(symbol, start, end))
    spot = np.full((3, (end-start)//FIVE), np.nan)
    perp = np.full_like(spot, np.nan)
    for begin, stop, period in periods:
        block = slice((begin-start)//FIVE, (stop-start)//FIVE)
        cash = spot_dir / f"{symbol}USDT-5m-{period}.zip"
        swap = futures_dir / f"{symbol}USDT-1m-{period}.zip"
        if cash.is_file():
            spot[:, block] = _read(cash, begin, stop, FIVE)
        if swap.is_file():
            bars = _read(swap, begin, stop, MINUTE).reshape(3, -1, 5)
            # A missing minute invalidates the close too, even if the fifth exists.
            complete = np.isfinite(bars[0]).all(axis=1)
            perp[0, block] = np.where(complete, bars[0, :, -1], np.nan)
            perp[1:, block] = bars[1:].sum(axis=2)
    return spot, perp


def _download(path, pair, daily):
    sidecar = path.with_suffix(".zip.CHECKSUM")
    if path.is_file() and sidecar.is_file():
        return  # Always rechecked by _read.
    freq = "daily" if daily else "monthly"
    url = f"{BASE}/{freq}/klines/{pair}/5m/{path.name}"
    checksum = archive._read(url + ".CHECKSUM", 512)
    digest = archive._digest(path.name, checksum)
    raw = path.read_bytes() if path.is_file() else archive._read(url, 2 * 1024 * 1024)
    archive._verify(path.name, raw, digest)
    if not path.exists():
        archive._save(path, raw)
    archive._save(sidecar, checksum)


def main(argv=None):
    parser = argparse.ArgumentParser(description="校验本地币安现货 5 分钟归档，指定 --download 才下载。")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--symbols", nargs="+", choices=archive.SYMBOLS, default=archive.SYMBOLS)
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="包含 UTC 月初")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="不含该 UTC 日期")
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args(argv)
    start, end = ((d-EPOCH).days * DAY for d in (args.start, args.end))
    for symbol in dict.fromkeys(args.symbols):
        missing = 0
        for begin, stop, period in _periods(symbol, start, end):
            path = args.cache_dir / f"{symbol}USDT-5m-{period}.zip"
            if args.download:
                args.cache_dir.mkdir(exist_ok=True, parents=True)
                _download(path, symbol+"USDT", stop-begin == DAY)
            rows = _read(path, begin, stop, FIVE)
            missing += np.isnan(rows[0]).sum()
        print(f"{symbol} 现货校验完成，缺少 {missing} 根 5 分钟线。")


if __name__ == "__main__":
    main()
