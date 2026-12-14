"""Read-only bridge to the repository's original ABU factor and indicator classes.

Run as a separate Python 3.6 process. Each input series is one contiguous stream
of completed UTC bars. One ABU trading step corresponds to one such bar.
"""
import hashlib
import json
import logging
import math
from pathlib import Path
import sys
from types import SimpleNamespace

HALF_HOUR = 30 * 60 * 1000
PERIODS = (300000, 900000, HALF_HOUR, 3600000, 14400000)


def validate(rows, period_ms=HALF_HOUR):
    if type(period_ms) is not int or period_ms not in PERIODS:
        raise ValueError("Supported bar lengths are 5, 15, 30, 60 and 240 minutes.")
    expected = None
    for row in rows:
        t, end = row.get("t"), row.get("end")
        if (type(t) is not int or type(end) is not int or t % period_ms or end != t + period_ms
                or (expected is not None and t != expected) or row.get("closed") is not True):
            raise ValueError("Expected contiguous, closed, UTC-aligned bars matching periodMs.")
        prices = [row.get(k) for k in ("o", "h", "l", "c", "v")]
        if not all(type(x) in (int, float) and math.isfinite(x) for x in prices):
            raise ValueError("Expected finite OHLCV values.")
        o, h, l, c, v = prices
        if v < 0 or not 0 < l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid OHLCV bar.")
        expected = end


def _indicators(prices, fast, slow):
    import numpy as np
    from abupy.IndicatorBu import ABuNDAtr, ABuNDMa, ABuNDMacd, ABuNDRsi

    close = prices.c
    dif, dea, hist = ABuNDMacd.calc_macd(close)
    # Original ABU RSI divides by 0 on one-sided or flat windows. Preserve the
    # 100/0 endpoints and encode undefined values (including warmup) as null.
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = ABuNDRsi.calc_rsi(close)
    atr = ABuNDAtr.atr14(prices.h, prices.l, close) if len(close) >= 2 else [float("nan")]
    return dict(maFast=ABuNDMa.calc_ma_from_prices(close, fast),
                maSlow=ABuNDMa.calc_ma_from_prices(close, slow),
                macdDif=dif, macdDea=dea, macdHist=hist, rsi=rsi, atr=atr)


def _analyze(rows, fast, slow, xd, period_ms=HALF_HOUR, indicators_only=False):
    validate(rows, period_ms)
    if not rows:
        return []
    import pandas as pd
    from abupy.FactorBuyBu.ABuFactorBuyBreak import AbuFactorBuyBreak, AbuFactorBuyPutBreak
    from abupy.FactorBuyBu.ABuFactorBuyDM import AbuDoubleMaBuy
    from abupy.FactorSellBu.ABuFactorSellDM import AbuDoubleMaSell

    prices = pd.DataFrame(rows, columns=["o", "h", "l", "c", "v"], dtype=float)
    indicators = _indicators(prices, fast, slow)

    def with_indicators(entry, i):
        for name, values in indicators.items():
            value = float(values[i])
            entry[name] = value if math.isfinite(value) else None
        return entry

    if indicators_only:
        return [with_indicators(dict(time=row["end"]), i) for i, row in enumerate(rows)]

    # ABU read_fit_day ignores the final index because buy_tomorrow needs
    # another execution slot. Leave one blank slot and reveal only today's
    # close to each factor. No quote from the execution bar is available here.
    visible = pd.DataFrame({"close": [float("nan")] * (len(rows)+1)})
    args = (None, visible, visible, None)
    buyers = {
        "breakLong": AbuFactorBuyBreak(*args, xd=xd),
        "breakShort": AbuFactorBuyPutBreak(*args, xd=xd),
        "maCrossLong": AbuDoubleMaBuy(*args, fast=fast, slow=slow),
    }
    # Keep ABU read_fit_day, fit_day, buy_tomorrow and the original skip_days.
    # Stop at the order boundary. ABU must never run its stock fill simulator.
    for factor in buyers.values():
        factor.make_buy_order = lambda day_ind: True

    # The sell factor's death cross is a long exit used here as a bearish
    # observation only. No economic position or stock order is opened.
    sell = AbuDoubleMaSell(*args, fast=fast, slow=slow)
    observed = []
    sell.sell_tomorrow = observed.append
    virtual_long = SimpleNamespace(expect_direction=1)

    output = []
    for i, row in enumerate(rows):
        visible.iat[i, 0] = row["c"]
        today = SimpleNamespace(key=i, close=row["c"])
        entry = dict(time=row["end"])
        for name, factor in buyers.items():
            entry[name] = factor.read_fit_day(today) is True
        observed.clear()
        if i >= slow:
            sell.read_fit_day(today, [virtual_long])
        entry["maCrossShort"] = bool(observed)
        output.append(with_indicators(entry, i))
    return output


def _runtime():
    import abupy
    import numpy
    import pandas
    from abupy.IndicatorBu import ABuNDBase

    root = Path(__file__).resolve().parents[2]
    sources = {}
    for module in (
            "abupy", "abupy.CoreBu.ABuPdHelper", "abupy.FactorBuyBu.ABuFactorBuyBase",
            "abupy.FactorBuyBu.ABuFactorBuyBreak", "abupy.FactorBuyBu.ABuFactorBuyDM",
            "abupy.FactorSellBu.ABuFactorSellBase", "abupy.FactorSellBu.ABuFactorSellDM",
            "abupy.IndicatorBu.ABuNDBase", "abupy.IndicatorBu.ABuNDMa",
            "abupy.IndicatorBu.ABuNDMacd", "abupy.IndicatorBu.ABuNDRsi", "abupy.IndicatorBu.ABuNDAtr"):
        path = Path(sys.modules[module].__file__).resolve()
        relative = path.relative_to(root).as_posix()
        sources[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(abupy=abupy.__version__, python=sys.version.split()[0], numpy=numpy.__version__,
                pandas=pandas.__version__, indicatorBackend=ABuNDBase.g_calc_type.name, sources=sources)


def run(inputs):
    logging.basicConfig(stream=sys.stderr)
    fast, slow, xd = (inputs.get(k, v) for k, v in (("fast", 5), ("slow", 20), ("xd", 20)))
    if not all(type(x) is int for x in (fast, slow, xd)) or not (0 < fast < slow and xd > 1):
        raise ValueError("Supply integer periods with 0 < fast < slow and xd > 1.")
    period_ms = inputs.get("periodMs", HALF_HOUR)
    indicators_only = inputs.get("indicatorsOnly", False)
    if type(indicators_only) is not bool:
        raise ValueError("indicatorsOnly must be a boolean.")
    data = {k: _analyze(rows, fast, slow, xd, period_ms, indicators_only)
            for k, rows in inputs["series"].items()}
    return dict(series=data, runtime=_runtime())


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as source:
        results = run(json.load(source))
    with open(sys.argv[2], "w", encoding="utf-8") as target:
        json.dump(results, target, allow_nan=False, separators=(",", ":"))
