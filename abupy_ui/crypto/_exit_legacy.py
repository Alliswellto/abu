"""Offline original ABU exit observations and target exposures on closed bars.

Each exit is timestamped at confirmation. The caller checks whether a position
was already open and handles execution on the next available minute.
"""
import hashlib
import json
import logging
import math
from pathlib import Path
import sys
from types import SimpleNamespace

from ._factor_legacy import HALF_HOUR, validate

XD = 10


def _exits(rows, sign):
    import pandas as pd
    from abupy.FactorSellBu.ABuFactorSellBreak import AbuFactorSellBreak

    # This factor supports longs. Negating closes for the short observation
    # reverses the ordering while preserving ABU's inclusion of tied extremes.
    visible = pd.DataFrame({"close": [float("nan")] * (len(rows) + 1)})
    factor = AbuFactorSellBreak(None, visible, visible, None, xd=XD)
    stamps = []

    def record(index, _factor):
        stamps.append(rows[index]["end"])

    order = SimpleNamespace(expect_direction=1, fit_sell_order=record)
    for i, bar in enumerate(rows):
        price = sign * bar["c"]
        visible.iat[i, 0] = price
        if i + 1 >= XD:
            # The final blank slot lets read_fit_day consider the last close
            # without revealing any future quote to sell_tomorrow.
            factor.read_fit_day(SimpleNamespace(key=i, close=price), [order])
    return stamps


def _exposure(key, rows):
    import pandas as pd
    from abupy.BetaBu.ABuAtrPosition import AbuAtrPosition
    from abupy.IndicatorBu import ABuNDAtr

    ratios = [None] * len(rows)
    if len(rows) < 2:
        return ratios
    prices = pd.DataFrame(rows, columns=["h", "l", "c"], dtype=float)
    atr = ABuNDAtr.atr21(prices.h, prices.l, prices.c)
    for i in range(1, len(rows)):
        if math.isfinite(atr[i]):
            close = rows[i]["c"]
            pos = AbuAtrPosition(kl_pd_buy={"atr21": float(atr[i])}, factor_name="ABU",
                                 symbol_name=key, bp=close, read_cash=1)
            ratios[i] = pos.fit_position(None) * close
    return ratios


def _runtime():
    import abupy
    import pandas
    from abupy.IndicatorBu import ABuNDBase

    root = Path(__file__).resolve().parents[2]
    sources = {}
    for name in ("abupy", "abupy.CoreBu.ABuPdHelper", "abupy.FactorSellBu.ABuFactorSellBase",
                 "abupy.FactorSellBu.ABuFactorSellBreak", "abupy.IndicatorBu.ABuNDBase",
                 "abupy.IndicatorBu.ABuNDAtr", "abupy.BetaBu.ABuPositionBase", "abupy.BetaBu.ABuAtrPosition"):
        path = Path(sys.modules[name].__file__).resolve()
        sources[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(abupy=abupy.__version__, python=sys.version.split()[0], pandas=pandas.__version__,
                indicatorBackend=ABuNDBase.g_calc_type.name, xd=XD, sources=sources)


def run(inputs):
    logging.basicConfig(stream=sys.stderr)
    series = {}
    period_ms = inputs.get("periodMs", HALF_HOUR)
    for key, bars in inputs["series"].items():
        validate(bars, period_ms)
        series[key] = dict(long=_exits(bars, 1), short=_exits(bars, -1), exposure=_exposure(key, bars))
    return dict(series=series, runtime=_runtime())


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as source:
        result = run(json.load(source))
    with open(sys.argv[2], "w", encoding="utf-8") as target:
        json.dump(result, target, allow_nan=False, separators=(",", ":"))
