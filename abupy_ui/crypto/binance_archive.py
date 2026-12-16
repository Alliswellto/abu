"""Download and validate public Binance USD-M BTC/ETH monthly archives.

Data and SHA-256 checksums: https://github.com/binance/binance-public-data
This module never sends account data. load_month reads only local files.
"""
import argparse
import csv
import hashlib
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from .candles import _bar

BASE = "https://data.binance.vision/data/futures/um/monthly"
SYMBOLS = ("BTC", "ETH")
MINUTE = 60_000
EIGHT_HOURS = 480 * MINUTE
PRICE_SOURCE = "Binance USD-M 1m trade open at funding minute, approximate mark"
KLINES = ("open_time,open,high,low,close,volume,close_time,quote_volume,count,"
          "taker_buy_volume,taker_buy_quote_volume,ignore")
RATES = "calc_time,funding_interval_hours,last_funding_rate"
BASE_VOLUME = re.compile(r"[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?")


def _month(symbol, year, month):
    if symbol not in SYMBOLS or type(year) is not int or type(month) is not int:
        raise ValueError("需要 BTC 或 ETH 和整数年月。")
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    next_month = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
    return int(first.timestamp()) * 1000, int(next_month.timestamp()) * 1000


def _files(symbol, year, month):
    _month(symbol, year, month)
    pair = symbol + "USDT"
    period = f"{year:04d}-{month:02d}.zip"
    return (f"klines/{pair}/1m/{pair}-1m-{period}", f"fundingRate/{pair}/{pair}-fundingRate-{period}")


def _digest(name, checksum):
    columns = checksum.decode("ascii").split()
    if len(columns) != 2 or columns[1] != name or not re.fullmatch(r"[a-fA-F0-9]{64}", columns[0]):
        raise ValueError(f"{name} 的 SHA-256 校验文件格式或文件名错误。")
    return columns[0].lower()


def _verify(name, blob, digest):
    if hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError(f"{name} 的 SHA-256 校验失败。")
    return digest


def _read(url, size):
    for attempt in range(4):
        try:
            with urlopen(url, timeout=20) as response:
                blob = response.read(size + 1)
                if len(blob) > size:
                    raise ValueError("归档大小超出范围。")
                return blob
        except (OSError, HTTPException) as exc:
            if attempt == 3 or (isinstance(exc, HTTPError) and exc.code < 500 and exc.code != 429):
                raise
            time.sleep(2**attempt)


def _save(path, blob):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(blob)
    Path(f.name).replace(path)


def _download(cache, relative):
    path = cache / Path(relative).name
    sidecar = path.with_suffix(".zip.CHECKSUM")
    url = BASE + "/" + relative
    checksum = _read(url + ".CHECKSUM", 512)
    digest = _digest(path.name, checksum)
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        blob = _read(url, 16 * 1024 * 1024)
        _verify(path.name, blob, digest)
        _save(path, blob)
    _save(sidecar, checksum)
    return path


def download_month(cache, symbol, year, month):
    cache.mkdir(parents=True, exist_ok=True)
    for relative in _files(symbol, year, month):
        _download(cache, relative)


def _is_first_kline(row, start):
    """Require the exact first minute and Binance's 12 numeric fields."""
    return (start is not None and len(row) == 12 and row[0] == str(start)
            and row[6] == str(start + MINUTE - 1) and row[8].isascii() and row[8].isdigit()
            and all(BASE_VOLUME.fullmatch(row[i]) for i in (1, 2, 3, 4, 5, 7, 9, 10, 11)))


def _rows(cache, relative, columns, hashes, *, headerless_start=None):
    path = cache / Path(relative).name
    blob = path.read_bytes()
    digest = _digest(path.name, path.with_suffix(".zip.CHECKSUM").read_bytes())
    hashes[path.name] = _verify(path.name, blob, digest)
    with ZipFile(io.BytesIO(blob)) as z:
        member = path.with_suffix(".csv").name
        if z.namelist() != [member] or z.getinfo(member).file_size > 32 * 1024 * 1024:
            raise ValueError(f"{path.name} 文件结构异常。")
        with z.open(member) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, strict=True)
            fields = columns.split(",")
            first = next(reader, [])
            if first != fields:
                if columns != KLINES or not _is_first_kline(first, headerless_start):
                    raise ValueError(f"{member} 归档列名不匹配。")
                yield first
            for row in reader:
                if len(row) != len(fields):
                    raise ValueError(f"{member} 归档列数不匹配。")
                yield row


def _attach_flow(bar, row):
    # Column 9 is in the same units as volume. Column 10 is quote currency.
    if not row[8].isascii() or not row[8].isdigit():
        raise ValueError("币安成交笔数须为非负整数。")
    count = int(row[8])
    if (count == 0) != (bar["v"] == 0):
        raise ValueError("币安成交笔数与成交量不符。")
    if not BASE_VOLUME.fullmatch(row[9]) or not BASE_VOLUME.fullmatch(row[5]):
        raise ValueError("币安主动买入量或总成交量格式错误。")
    try:
        buy = Decimal(row[9])
        # Compare the original decimals before any float rounding.
        if not buy.is_finite() or not 0 <= buy <= Decimal(row[5]):
            raise ValueError("币安主动买入量必须在零与总成交量之间。")
    except InvalidOperation as exc:
        raise ValueError("币安主动买入量格式错误。") from exc
    if buy and not float(buy):
        raise ValueError("币安主动买入量超出数值精度。")
    bar.update(buy=float(buy), count=count)


def load_month(cache: Path, symbol: str, year: int, month: int, *, flow: bool = False) -> dict:
    """Verify both archives and load [start, end) in UTC, preserving realized rates.

    Only BTC/ETH months with complete eight-hourly settlements are accepted.
    Funding marks are approximated by the trade open of the settlement minute.
    With flow=True, each bar includes taker buy volume in base units and trade count.
    """
    if type(flow) is not bool:
        raise ValueError("flow 必须是布尔值。")
    start, end = _month(symbol, year, month)
    klines, rates = _files(symbol, year, month)
    hashes, bars, funding, opens = {}, [], [], {}
    # Some 2020 and 2021 USD-M minute archives begin with the first bar.
    legacy_start = start if year in (2020, 2021) else None
    for row in _rows(cache, klines, KLINES, hashes, headerless_start=legacy_start):
        t = int(row[0])
        if t >= end or t != start + len(bars) * MINUTE or int(row[6]) != t + MINUTE - 1:
            raise ValueError("币安分钟行情缺失、重复或时间边界错误。")
        bars.append(_bar(t, t + MINUTE, *row[1:6], True))
        if flow:
            _attach_flow(bars[-1], row)
        if t % EIGHT_HOURS == 0:
            opens[t] = row[1]
    if len(bars) != (end - start) // MINUTE:
        raise ValueError("币安月份分钟行情不完整。")
    for stamp, interval, rate in _rows(cache, rates, RATES, hashes):
        t = int(stamp) // MINUTE * MINUTE
        if interval != "8" or t >= end or t != start + len(funding) * EIGHT_HOURS:
            raise ValueError("币安结算时间缺失、重复或不符合八小时周期。")
        # The archive uses both decimal and scientific notation. Keep the
        # original string so the simulator can account in Decimal precision.
        try:
            if not Decimal(rate).is_finite():
                raise ValueError("币安资金费率非有限值。")
        except InvalidOperation as exc:
            raise ValueError("币安资金费率格式错误。") from exc
        funding.append(dict(fundingTime=t, realizedRate=rate, markPrice=opens[t]))
    if len(funding) != (end - start) // EIGHT_HOURS:
        raise ValueError("币安月份资金费结算不完整。")
    return dict(start=start, end=end, symbol=symbol, source="Binance", instId=symbol + "USDT",
                bars=bars, funding=funding, markPriceSource=PRICE_SOURCE, sha256=hashes)


def main(argv=None):
    parser = argparse.ArgumentParser(description="下载并校验币安 USD-M 永续合约月度分钟行情和资金费。")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--start-month", type=int, default=1)
    parser.add_argument("--end-month", type=int, default=12, help="包含该月")
    parser.add_argument("--symbols", nargs="+", choices=SYMBOLS, default=SYMBOLS)
    parser.add_argument("--verify-only", action="store_true", help="只校验本地归档，不联网")
    args = parser.parse_args(argv)
    if not 1 <= args.start_month <= args.end_month <= 12:
        parser.error("月份范围必须在 1 至 12 之间且按时间升序。")
    jobs = [(args.cache_dir, s, args.year, m) for m in range(args.start_month, args.end_month+1)
            for s in dict.fromkeys(args.symbols)]

    def verify(job):
        if not args.verify_only:
            download_month(*job)
        sample = load_month(*job)
        return f"{job[1]}USDT {job[2]}-{job[3]:02d}  分钟线 {len(sample['bars'])}  资金费 {len(sample['funding'])}"

    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(verify, jobs):
            print(result, flush=True)


if __name__ == "__main__":
    main()
