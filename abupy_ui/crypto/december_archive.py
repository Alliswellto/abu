"""Binance USD-M BTC/ETH, 1–13 December 2026 UTC. Only the CLI fetches data.

Daily archive checksums come from Binance. The public funding API has no
detached checksum, so the exact response bytes used for the study are pinned.
Open interest is loaded separately through oi_archive.load_period.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import binance_archive as archive
from .binance_archive import EIGHT_HOURS, MINUTE
from .candles import _bar

DAY = 1440 * MINUTE
START = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()) * 1000
END = START + 13 * DAY
KLINES_URL = archive.BASE.rsplit("/", 1)[0] + "/daily/klines"
FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
FUNDING_SHA256 = {
    "BTC": "48e3a13ad7f0fac1d3915e2862305542b57a6c0d523fe10b77eda18c80eb18bc",
    "ETH": "83333ad69d4ba6f2ae48edc621e5c1aec6555b070eb338565fff97c2a5ea987f",
}


def _days(pair):
    for i, start in enumerate(range(START, END, DAY), 1):
        yield start, f"{pair}-1m-2026-12-{i:02d}.zip"


def _rates_name(pair):
    return f"{pair}-fundingRate-2026-12-01_2026-12-13.json"


def _download_day(cache, pair, name):
    path = cache / name
    sidecar = path.with_suffix(".zip.CHECKSUM")
    if path.is_file() and sidecar.is_file():
        return  # load_december rechecks both before use.
    url = f"{KLINES_URL}/{pair}/1m/{name}"
    checksum = archive._read(url + ".CHECKSUM", 512)
    digest = archive._digest(name, checksum)
    raw = path.read_bytes() if path.is_file() else archive._read(url, 2 * 1024 * 1024)
    archive._verify(name, raw, digest)
    if not path.exists():
        archive._save(path, raw)
    archive._save(sidecar, checksum)


def _download(cache, symbol):
    cache.mkdir(parents=True, exist_ok=True)
    pair = symbol + "USDT"
    path = cache / _rates_name(pair)
    if not path.is_file():
        # The API endTime is inclusive. Keep this query identical for replay.
        url = f"{FUNDING_URL}?symbol={pair}&startTime={START}&endTime={END-1}&limit=100"
        raw = archive._read(url, 128 * 1024)
        archive._verify(path.name, raw, FUNDING_SHA256[symbol])
        archive._save(path, raw)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda name: _download_day(cache, pair, name), (name for _, name in _days(pair))))


def _rates(cache, symbol, hashes):
    pair = symbol + "USDT"
    name = _rates_name(pair)
    raw = (cache / name).read_bytes()
    hashes[name] = archive._verify(name, raw, FUNDING_SHA256[symbol])
    rates = json.loads(raw)
    if not isinstance(rates, list) or len(rates) != (END - START) // EIGHT_HOURS:
        raise ValueError("币安资金费结算不完整。")
    for t, row in zip(range(START, END, EIGHT_HOURS), rates):
        if not isinstance(row, dict) or row.get("symbol") != pair:
            raise ValueError("币安资金费交易对不匹配。")
        stamp = row.get("fundingTime")
        if type(stamp) is not int or stamp // MINUTE * MINUTE != t:
            raise ValueError("币安资金费结算时间错误或缺少八小时结算。")
        rate = row.get("fundingRate")
        try:
            if not isinstance(rate, str) or not Decimal(rate).is_finite():
                raise ValueError("币安资金费率缺失或非有限。")
        except InvalidOperation as exc:
            raise ValueError("币安资金费率格式错误。") from exc
        yield t, rate


def load_december(cache: Path, symbol: str) -> dict:
    """Offline equivalent of load_month(..., flow=True) for [START, END)."""
    if symbol not in archive.SYMBOLS:
        raise ValueError("请选择 BTC 或 ETH。")
    pair = symbol + "USDT"
    hashes, bars, opens = {}, [], {}
    for day, name in _days(pair):
        expected = day
        for row in archive._rows(cache, name, archive.KLINES, hashes):
            t = int(row[0])
            if t != expected or t >= day + DAY or int(row[6]) != t + MINUTE - 1:
                raise ValueError(f"{name} 分钟行情缺失、重复或时间边界错误。")
            bar = _bar(t, t + MINUTE, *row[1:6], True)
            archive._attach_flow(bar, row)
            bars.append(bar)
            if t % EIGHT_HOURS == 0:
                opens[t] = row[1]
            expected += MINUTE
        if expected != day + DAY:
            raise ValueError(f"{name} 分钟行情不完整。")
    # Match the monthly replay convention even though the API includes markPrice.
    funding = [dict(fundingTime=t, realizedRate=rate, markPrice=opens[t])
               for t, rate in _rates(cache, symbol, hashes)]
    return dict(start=START, end=END, symbol=symbol, source="Binance", instId=pair,
                bars=bars, funding=funding, markPriceSource=archive.PRICE_SOURCE, sha256=hashes)


def main(argv=None):
    parser = argparse.ArgumentParser(description="下载并校验币安 2026 年 12 月 1 至 13 日永续分钟行情和资金费。")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--symbols", nargs="+", choices=archive.SYMBOLS, default=archive.SYMBOLS)
    parser.add_argument("--verify-only", action="store_true", help="只校验本地归档，不联网")
    args = parser.parse_args(argv)
    for symbol in dict.fromkeys(args.symbols):
        if not args.verify_only:
            _download(args.cache_dir, symbol)
        data = load_december(args.cache_dir, symbol)
        print(f"{data['instId']}  分钟线 {len(data['bars'])}  资金费 {len(data['funding'])}", flush=True)


if __name__ == "__main__":
    main()
