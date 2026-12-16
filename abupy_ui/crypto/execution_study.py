"""Run the frozen offline 10x study on the project's verified BTC/ETH archives."""
import argparse
import hashlib
import json
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import confirmation_study, contract_replay, entry_points, execution, rotation
from .entry_study import REPORTS
from .mark_archive import load_marks
from .timing import MINUTE

PLAN = "00d1a7eea1510bd3f9c29f31fc48633cf273edc41080cc5bf1ebd24c6e4972d2"
FOLLOWUP = "8891f780b07e7ba9424be8968b8b15ca55870cee02f30df99133b22cf021f0b2"
DEVELOPMENT = (2022, 2023, 2024)
REVIEW = (confirmation_study.SPAN, 2020, 2021)
DECISION = ("base", "nextOpen", "allShock")


def _verified_samples(cache, year):
    samples, start, end, interest, coverage = confirmation_study.load(cache, year)
    previous = json.loads((REPORTS / "cycle-study.json").read_bytes())["confirmation"]["windows"]
    w = next(row for row in previous if row["year"] == year)
    if (start, end, coverage) != (w["start"], w["end"], w["coverage"]):
        raise ValueError("第五轮归档或时间范围已改变。")
    return samples, start, end, interest


def load_market(cache, year):
    """Read one verified minute archive for a subsequent cross-year replay."""
    samples, start, end, _ = _verified_samples(cache, year)
    for sample in samples.values():
        sample["bars"] = entry_points.validate_minutes(sample["bars"], sample["start"], end)
    return _market(cache, samples, start, end)


def load(cache, year, executable, *, build_books=None):
    samples, start, end, interest = _verified_samples(cache, year)
    five, fast, medium, _ = entry_points.inputs(samples, executable)
    if build_books is not None:
        books = build_books(five, fast, medium)
    else:
        books = {}
        for lag in (5, 15):
            delay = lag * MINUTE
            groups = rotation.books(five, fast, medium, interest, delay=delay)
            books[lag] = confirmation_study.partition(groups, five, medium, delay)["agree"]
            del groups
    del five, fast, medium
    return _market(cache, samples, start, end), books


def _market(cache, samples, start, end):
    origin = samples["BTC"]["start"]
    coins = {}
    for symbol, sample in samples.items():
        bars = np.array([[row[k] for row in sample["bars"]] for k in ("o", "h", "l", "c", "v")])
        marks = load_marks(cache, symbol, origin, end)
        if sample["start"] != origin or bars.shape != (5, marks.shape[1]):
            raise ValueError("标记价与成交价未对齐。")
        funding = {}
        for f in sample["funding"]:
            i, remainder = divmod(f["fundingTime"] - origin, MINUTE)
            if remainder or not 0 <= i < marks.shape[1] or i in funding:
                raise ValueError("资金费时间无效。")
            # Missing marks outside actual positions never enter the ledger.
            funding[i] = Decimal(str(marks[0, i])) * Decimal(f["realizedRate"])
        if set(funding) != set(range(0, marks.shape[1], 480)):
            raise ValueError("本次回放需要每八小时的完整资金费率。")
        spec = contract_replay._spec(symbol, sample["instrument"])
        coins[symbol] = execution.Coin(bars, marks, funding, spec)
    return execution.Market(origin, start, end, coins)


def features(market, symbol, event):
    """Use completed candles only, including for signals filled intraminute."""
    i = market.index(event["time"])
    if i < 2881:
        raise ValueError("入场特征缺少两天历史。")
    _, h, low, c, v = market.coins[symbol].bars[:, :i]
    other = market.coins["BTC" if symbol == "ETH" else "ETH"].bars[3, :i]
    atr = event["atr"]
    body = (c[-1] - low[-5:].min()) / max(h[-5:].max() - low[-5:].min(), 1e-12)
    relative_volume = v[-60:].mean() / max(v[-1500:-60].mean(), 1e-12)
    row = [int(symbol == "ETH"), atr / c[-1], body, (event["level"] - c[-1]) / atr,
           relative_volume, (c[-1] - c[-60:].mean()) / atr]
    for n in (5, 15, 60, 720, 2880):
        change = c[-1] / c[-1-n] - 1
        row.extend((change, change - (other[-1] / other[-1-n] - 1)))
    return [float(x) for x in row]


def training(market, orders):
    """Independent hypothetical fills, never cut an outcome at the train boundary."""
    rows = []
    for i, _, _, _, s, event in execution.touches(market, orders):
        if market.stamp(i + execution.HOLD) > market.end:
            continue
        result = execution.replay(market, {s: [event]}, "touch", "base")
        if result["n"]:
            rows.append((event["time"], features(market, s, event), result["net"]))
    return dict(rows=rows, start=market.start, end=market.end)


def filtered(market, orders, model):
    accepted = {}
    for s, events in orders.items():
        longs = [p for p in events if p["direction"] == "long"]
        X = [features(market, s, event) for event in longs]
        scores = entry_points.predict(model, X, market.start)
        accepted[s] = [event for event, value in zip(longs, scores) if value > 0]
    return accepted


def compare(market, books, model=None):
    groups = {}
    for rule in (*execution.RULES, *execution.EXPLORATORY):
        groups[rule] = {case: execution.replay(market, book, rule, case)
                        for case, book in cases(books)}
    if model is not None:
        accepted = {lag: filtered(market, orders, model) for lag, orders in books.items()}
        groups["model"] = {case: execution.replay(market, book, "touch", case)
                           for case, book in cases(accepted)}
    return groups


def cases(books):
    for case in execution.CASES:
        yield case, books[15 if case in ("late", "joint", "allShock") else 5]


def scores(windows):
    if not all(year in windows for year in DEVELOPMENT):
        raise ValueError("规则选择需要 2022 至 2024 年全部窗口。")
    result = {}
    for rule in execution.RULES:
        value = 0.
        for year in DEVELOPMENT:
            runs = [windows[year][rule][case] for case in DECISION]
            value += min(r["net"] for r in runs) - max(r["loss"] for r in runs)
        result[rule] = value
    return result


def review_market(year, market):
    # The verified daily and monthly mark series both have a 24-minute gap
    # on Dec 17 during a position. Compare the same complete days for all rules.
    if year == 2020:
        return replace(market, end=min(market.end, 1608163200000))
    return market


def study(loader):
    windows, batches, reversed_ties, periods = {}, [], {}, {}
    for year in DEVELOPMENT:
        market, books = loader(year)
        periods[year] = [market.start, market.end]
        batches.append(training(market, books[5]))
        windows[year] = compare(market, books)
        print(year, "done", flush=True)
        del market, books
    ranking = scores(windows)
    chosen = max(ranking, key=ranking.get)
    print("Selection", chosen, ranking, flush=True)
    model = entry_points.fit(batches)
    for year in REVIEW:
        market, books = loader(year)
        market = review_market(year, market)
        periods[year] = [market.start, market.end]
        windows[year] = compare(market, books, model if year == confirmation_study.SPAN else None)
        reversed_ties[year] = {rule: {case: execution.replay(market, book, rule, case, eth_first=True)["net"]
                                      for case, book in cases(books)}
                               for rule in dict.fromkeys(("touch", chosen, "trail", "strongTrail", *execution.EXPLORATORY))}
        print(year, "done", flush=True)
        del market, books
    return dict(plan=PLAN, followup=FOLLOWUP, periods=periods, selected=chosen, scores=ranking, windows=windows,
                trainingRows=[len(b["rows"]) for b in batches], ethFirst=reversed_ties)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请设置原版 ABU 解释器。")
    if hashlib.sha256((REPORTS / "execution-plan.md").read_bytes()).hexdigest() != PLAN:
        raise ValueError("第六轮研究方案已改变。")
    if hashlib.sha256((REPORTS / "execution-followup.md").read_bytes()).hexdigest() != FOLLOWUP:
        raise ValueError("第六轮补充对照已改变。")
    result = study(lambda y: load(args.external_dir, y, args.legacy_python))
    args.output_dir.mkdir(exist_ok=True, parents=True)
    (args.output_dir / "execution-study.json").write_text(
        json.dumps(result, allow_nan=False, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
