"""Read verified local USD-M markPriceKlines without any network requests."""
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from . import binance_archive as archive
from .binance_archive import MINUTE

DAY = 1440 * MINUTE


def _read(path, start):
    blob = path.read_bytes()
    digest = archive._digest(path.name, path.with_suffix(".zip.CHECKSUM").read_bytes())
    archive._verify(path.name, blob, digest)
    member = path.with_suffix(".csv").name
    with ZipFile(BytesIO(blob)) as z:
        if z.namelist() != [member] or z.getinfo(member).file_size > 32 * 1024 * 1024:
            raise ValueError(f"{path.name} 标记价格归档文件结构异常。")
        csv = BytesIO(z.read(member))

    # Unlike trade archives, headerless mark files can lack the first day.
    first = csv.readline().decode("utf-8-sig").strip()
    if first != archive.KLINES:
        fields = first.split(",")
        if (datetime.fromtimestamp(start // 1000, timezone.utc).year > 2022
                or not fields[0].isdigit() or not archive._is_first_kline(fields, int(fields[0]))):
            raise ValueError(f"{path.name} 标记价格列名不匹配。")
        csv.seek(0)
    if csv.tell() == csv.getbuffer().nbytes:
        raise ValueError(f"{path.name} 标记价格归档为空。")
    data = np.loadtxt(csv, delimiter=",", comments=None, ndmin=2)
    if data.shape[1] != 12 or not np.isfinite(data).all():
        raise ValueError(f"{path.name} 标记价格列数不匹配或含非有限值。")
    return data


def _merge(path, start, target):
    if not path.is_file():
        return
    data = _read(path, start)
    times = data[:, 0]
    if (times[0] < start or times[-1] >= start + target.shape[1] * MINUTE
            or np.any(times % MINUTE) or np.any(np.diff(times) <= 0)
            or not np.array_equal(times + MINUTE - 1, data[:, 6])):
        raise ValueError(f"{path.name} 标记价格分钟重复、错序或超出时间边界。")
    o, h, low, c = prices = data[:, 1:5].T
    if not np.all((low > 0) & (low <= o) & (low <= c) & (h >= o) & (h >= c)):
        raise ValueError(f"{path.name} 标记价格 OHLC 无效。")
    indices = (times.astype(np.int64) - start) // MINUTE
    known = np.isfinite(target[0, indices])
    if not np.array_equal(target[:, indices[known]], prices[:, known]):
        raise ValueError(f"{path.name} 日包和月包的标记价格冲突。")
    target[:, indices] = prices


def load_marks(cache: Path, symbol: str, start: int, end: int) -> np.ndarray:
    """Return a (4, minutes) OHLC grid over UTC days [start, end) in ms.

    Only missing minutes are sought in daily files. Never interpolate a gap.
    Callers must reject non-finite marks during exposure or funding settlement.
    """
    if (symbol not in archive.SYMBOLS or type(start) is not int or type(end) is not int
            or start % DAY or end % DAY or end <= start):
        raise ValueError("需要 BTC 或 ETH 及按 UTC 整日对齐的起止毫秒时间。")
    folder = cache / "markPriceKlines"
    result = np.full((4, (end - start) // MINUTE), np.nan)
    cursor = start
    while cursor < end:
        stamp = datetime.fromtimestamp(cursor // 1000, timezone.utc)
        first, after = archive._month(symbol, stamp.year, stamp.month)
        month = np.full((4, (after - first) // MINUTE), np.nan)
        _merge(folder / f"{symbol}USDT-1m-{stamp:%Y-%m}.zip", first, month)
        stop = min(after, end)
        for day in range(cursor, stop, DAY):
            i = (day - first) // MINUTE
            block = month[:, i:i + 1440]
            if np.isnan(block[0]).any():
                date = datetime.fromtimestamp(day // 1000, timezone.utc)
                _merge(folder / f"{symbol}USDT-1m-{date:%Y-%m-%d}.zip", day, block)
        result[:, (cursor - start) // MINUTE:(stop - start) // MINUTE] = (
            month[:, (cursor - first) // MINUTE:(stop - first) // MINUTE])
        cursor = stop
    return result
