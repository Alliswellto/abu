"""Binance USD-M open interest, from checksummed daily public metrics archives.

Only explicit download commands access the network. load_period reads local ZIPs.
"""
import argparse
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError

from .binance_archive import BASE, BASE_VOLUME, MINUTE, SYMBOLS, _digest, _read, _rows, _save, _verify

METRICS = BASE.rsplit("/", 1)[0] + "/daily/metrics"
COLUMNS = ("create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
           "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio")
FIVE = 5 * MINUTE
DAY = 24 * 60 * MINUTE
EPOCH = date(1970, 1, 1)
# In the BTC archive through 00:35 UTC on 21 May 2021 a snapshot can be
# published twice. Only an identical second copy is harmless.
_REPEAT_START = (date(2021, 1, 1) - EPOCH).days * DAY
_REPEAT_END = (date(2021, 5, 21) - EPOCH).days * DAY + 35 * MINUTE
SLOTS = {f"{n // 60:02d}:{n % 60:02d}:00": n * MINUTE for n in range(0, 1440, 5)}


def _days(symbol, start, end):
    if (symbol not in SYMBOLS or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= ((date.max - EPOCH).days + 1) * DAY):
        raise ValueError("请选择 BTC 或 ETH 和有效 UTC 毫秒起止时间。")
    return range(start - start % DAY, end, DAY)


def _name(symbol, day):
    stamp = EPOCH + timedelta(days=day // DAY)
    return f"{symbol}USDT-metrics-{stamp}.zip"


def _download(cache, symbol, day, read=None):
    if read is None:
        read = _read
    name = _name(symbol, day)
    path = cache / name
    sidecar = path.with_suffix(".zip.CHECKSUM")
    url = f"{METRICS}/{symbol}USDT/{name}"
    if path.is_file() and sidecar.is_file():
        _verify(name, path.read_bytes(), _digest(name, sidecar.read_bytes()))
        return
    checksum = read(url + ".CHECKSUM", 512)
    digest = _digest(name, checksum)
    blob = path.read_bytes() if path.exists() else read(url, 2 * 1024 * 1024)
    _verify(name, blob, digest)
    if not path.exists():
        _save(path, blob)
    _save(sidecar, checksum)


def _volume(text):
    if not BASE_VOLUME.fullmatch(text):
        raise ValueError("币安未平仓量或名义价值格式错误。")
    number = float(text)
    try:
        if math.isfinite(number) and (number or Decimal(text).is_zero()):
            return number
    except InvalidOperation:
        pass
    raise ValueError("币安未平仓量或名义价值超出数值范围。")


def load_period(cache: Path, symbol: str, start: int, end: int, *, hashes=None) -> dict:
    """Return UTC snapshot ms -> base-asset open interest in [start, end).

    Daily CSV rows can be unordered. Absent days, missing slots and zeroed
    metrics stay absent. A present ZIP must have a valid detached checksum.
    Snapshot timestamps are not publication times. Apply a lag before use.
    """
    if hashes is None:
        hashes = {}
    result = {}
    for day in _days(symbol, start, end):
        name = _name(symbol, day)
        if not (cache / name).is_file():
            continue
        prefix = f"{EPOCH + timedelta(days=day // DAY)} "
        snapshots = {}
        duplicates = {}
        for row in _rows(cache, name, COLUMNS, hashes):
            timestamp, pair, quantity, notional = row[:4]
            if pair != symbol + "USDT":
                raise ValueError(f"{name} 交易对不匹配。")
            slot = SLOTS.get(timestamp[len(prefix):])
            if not timestamp.startswith(prefix) or slot is None:
                raise ValueError(f"{name} 日期错误或时间未对齐至五分钟。")
            stamp = day + slot
            if stamp in snapshots:
                if duplicates.pop(stamp, None) == row:
                    continue
                raise ValueError(f"{name} 未平仓量时间重复。")
            if symbol == "BTC" and _REPEAT_START <= stamp <= _REPEAT_END:
                duplicates[stamp] = row
            # The quantity is in BTC or ETH. The USDT field is a quality
            # check only, never an input to changes in open interest.
            base, quote = _volume(quantity), _volume(notional)
            snapshots[stamp] = base if quote else 0.
        for stamp in sorted(snapshots):
            if start <= stamp < end and snapshots[stamp]:
                result[stamp] = snapshots[stamp]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="下载并校验币安 USD-M 永续合约五分钟未平仓量日档。")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="UTC 起始日，包含当天")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="UTC 截止日，不含当天")
    parser.add_argument("--symbols", nargs="+", choices=SYMBOLS, default=SYMBOLS)
    parser.add_argument("--verify-only", action="store_true", help="只校验本地归档，不联网")
    args = parser.parse_args(argv)
    if not EPOCH <= args.start < args.end:
        parser.error("日期必须从 1970-01-01 起，且起始日早于截止日。")
    start, end = ((d - EPOCH).days * DAY for d in (args.start, args.end))
    symbols = list(dict.fromkeys(args.symbols))

    def fetch(job):
        try:
            _download(args.cache_dir, *job)
        except HTTPError as error:
            if error.code != 404:
                raise
            print(f"未发布日档 {_name(*job)}", flush=True)

    if not args.verify_only:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
        jobs = ((s, d) for s in symbols for d in _days(s, start, end))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for _ in pool.map(fetch, jobs):
                pass
    for symbol in symbols:
        hashes = {}
        available = load_period(args.cache_dir, symbol, start, end, hashes=hashes)
        print(f"{symbol}USDT  日档 {len(hashes)}/{(end - start) // DAY}  "
              f"有效快照 {len(available)}  缺测 {(end - start) // FIVE - len(available)}", flush=True)


if __name__ == "__main__":
    main()
