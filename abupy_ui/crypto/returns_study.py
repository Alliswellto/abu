"""Compare exits at matched entries and in a single simulated futures wallet."""
import argparse
import csv
import json
import math
import os
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from statistics import fmean, median

from . import execution as ex, execution_study, monthly, opportunity_study
from .timing import MINUTE

TRAIN = (2021, 2022, 2023, 2024)
RECENT = 202526
DECISION = ("base", "nextOpen", "allShock")
CASES = DECISION + ("fee", "late")
SIDES = (("BTC", "long"), ("BTC", "short"), ("ETH", "long"), ("ETH", "short"))
M = ex.Management
# Hours from entry. The first target is independent of the initial stop.
RULES = {
    "base": (24, M()), "quarter": (24, M(quarters=1)), "bank": (24, M(quarters=3)),
    "run": (24, M(quarters=0)), "full": (24, M(quarters=4)),
    "higher": (24, M(target_r=D("1.5"))), "double": (24, M(target_r=D(2))),
    "tight": (24, M(stop_atr=2)), "halfday": (12, M()), "two": (48, M()),
    "three": (72, M()), "runner": (48, M(quarters=1)),
    "trail": (24, M(lock="trail")), "steps": (24, M(lock="steps")),
    "trail48": (48, M(quarters=1, lock="trail")),
    "steps48": (48, M(quarters=1, lock="steps")),
    "ride": (48, M(quarters=0, lock="steps")),
}
# Each tuple is in SIDES order. None omits that side before matching.
DIRECTION = {
    "omit": ("base", None, "base", "base"),
    "let": ("run", None, "run", "base"),
    "mixed": ("run", None, "run", "halfday"),
    "both": ("run", "halfday", "run", "halfday"),
}
EXTRA = {
    "eth72": ("base", "base", "base", "three"),
    "blend": ("quarter", "base", "quarter", "three"),
    "protect": ("equivalent", "base", "equivalent", "three"),
}
SIZES = {"fixed": (False, None), "reinvest": (True, None),
         "stable": (False, D(".03")), "risk": (True, D(".03"))}


def settings(rule, reinvest=False):
    hours, control = (24, M(quarters=1, lock="equivalent")) if rule == "equivalent" else RULES[rule]
    return hours*60, replace(control, reinvest=reinvest)


def score(windows):
    if set(windows) != set(TRAIN):
        raise ValueError("退出规则只能用指定的四个开发年度评分。")
    total = 0.
    for window in windows.values():
        rows = [window[k] for k in DECISION]
        if any("unavailable" in r for r in rows):
            return None
        total += min(r["net"] for r in rows) - max(r["loss"] for r in rows)
    return total


def learn(history):
    """Earlier, completed windows only. Compare exits with the same fills."""
    def value(rule, symbol, side):
        total = 0.
        for year in history.values():
            means = []
            for case in DECISION:
                gains = [t.get(rule) for t in year[case]
                         if (t["symbol"], t["direction"]) == (symbol, side)]
                if not gains or None in gains:
                    return -math.inf
                means.append(fmean(gains))
            total += min(means)
        return total

    return {key: max(RULES, key=lambda name: value(name, *key)) for key in SIDES}


def describe(trades):
    values = [t["net"] for t in trades]
    losses = [v for v in values if v < 0]
    return dict(mean=fmean(values) if values else None, median=median(values) if values else None,
                losing=len(losses), grossLoss=math.fsum(losses), worst=min(values, default=None))


def paired_stats(before, after):
    fields = ("symbol", "direction", "entry", "price", "q")
    if len(before) != len(after) or any(a[k] != b[k] for a, b in zip(before, after) for k in fields):
        raise ValueError("固定入场对照的时间、方向、价格和数量必须相同。")
    diff = [b["net"]-a["net"] for a, b in zip(before, after)]
    return dict(improved=sum(x > 0 for x in diff), worse=sum(x < 0 for x in diff),
                unchanged=diff.count(0.), change=math.fsum(diff), **describe(after))


def simulate(market, book, case, mapping, size="fixed", *, monthly_report=False):
    tracker = monthly.Tracker(market) if monthly_report else None
    reinvest, risk = SIZES[size]
    rules = {key: settings(rule, reinvest) for key, rule in mapping.items() if rule}
    events = {s: [e for e in group if (s, e["direction"]) in rules] for s, group in book.items()}
    try:
        r = ex.replay(market, events, "floor", case, allow_shorts=True, cooldown=60*MINUTE,
                      by_side=rules, risk=risk, trace=tracker.observe if tracker else None,
                      on_touch=tracker.touch if tracker else None)
    except ex.MissingMark as error:
        return dict(unavailable=str(error))
    if tracker:
        r["monthly"] = tracker.finish(r, events)
    r.update(describe(r["trades"]))
    return r


def matched(market, book, case, baseline, rules, training=False):
    """Replay exits independently. No hypothetical balance is carried to another signal."""
    events = {(s, e["time"], e["direction"]): e for s, rows in book.items() for e in rows}
    fee = D(".0015") if case in ("fee", "allShock") else ex.engine.FEE_RATE
    delayed = case in ("nextOpen", "allShock")
    equity = ex.CAPITAL
    for t in baseline:
        symbol, side = t["symbol"], t["direction"]
        event = events[symbol, t["signal"], side]
        hit = market.index(t["hit"])
        i, price, _ = ex._entry(market.coins[symbol], event, hit, "floor", delayed, market.index(market.end))
        if market.stamp(i) != t["entry"]:
            raise ValueError("原始入场时间不一致。")
        if training and i + 72*60 > market.index(market.end):
            break
        options = {"base": t}
        for name in rules[symbol, side] - {"base"}:
            hold, policy = settings(name)
            try:
                result = ex._trade(market, symbol, event, hit, i, price, equity, float(equity),
                                   fee, "floor", hold, None, policy)
            except ex.MissingMark:
                options[name] = None
                continue
            if not result:
                raise ValueError("锁定的入场无法重放。")
            u = ex.engine._out(result[0])
            u["direction"] = side
            paired_stats([t], [u])
            options[name] = u
        yield t, options
        equity = D(str(t["balance"]))


def training(market, books, base):
    records = {}
    for case in DECISION:
        if "unavailable" in base[case]:
            records[case] = []
            continue
        rows = matched(market, books[case], case, base[case]["trades"],
                       dict.fromkeys(SIDES, set(RULES)), training=True)
        records[case] = [dict(symbol=t["symbol"], direction=t["direction"],
                              **{k: v["net"]-t["net"] if v else None for k, v in variants.items()})
                         for t, variants in rows]
    return records


def compare(market, book, case, base, policies):
    if "unavailable" in base:
        return {k: base for k in policies}
    needed = {key: {policy[key] for policy in policies.values()} for key in SIDES}
    rows = list(matched(market, book, case, base["trades"], needed))
    result = {}
    for name, policy in policies.items():
        ts = [choices[policy[t["symbol"], t["direction"]]] for t, choices in rows]
        if None in ts:
            result[name] = dict(unavailable="对照持仓缺标记价。")
            continue
        stats = paired_stats(base["trades"], ts)
        stats["exits"] = [{k: t[k] for k in ("entry", "exit", "exitPrice", "reason", "partAt",
                                              "partQ", "partPrice", "fees", "slip", "funded", "net")}
                          for t in ts]
        result[name] = stats
    return result


def entry_changes(before, independent, actual):
    """Join by entry identity. A later, blocked signal is not a zero-return trade."""
    def key(t):
        return t["entry"], t["symbol"], t["direction"]

    if len(before) != len(independent):
        raise ValueError("逐笔对照不完整。")
    originals = {}
    for a, b in zip(before, independent):
        if a["entry"] != b["entry"]:
            raise ValueError("逐笔对照顺序不一致。")
        originals[key(a)] = (a, b)
    filled = {key(t): t for t in actual}
    if len(filled) != len(actual) or len(originals) != len(before):
        raise ValueError("重复开仓。")
    for k in sorted(originals.keys() | filled.keys()):
        yield (*originals.get(k, (None, None)), filled.get(k))


def export_changes(window, path):
    """One row per matched, missed or additional position in the ETH duration test."""
    before, after = (window["fixed"][name]["base"] for name in ("base", "eth72"))
    same = window["paired"]["base"]["eth72"]
    if any("unavailable" in row for row in (before, after, same)):
        raise ValueError("持仓标记价缺失，不能导出该对照。")

    def date(t):
        return datetime.fromtimestamp(t/1000, timezone.utc).strftime("%Y-%m-%d %H:%M")

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["开仓 UTC", "币种", "方向", "成交价", "数量", "连续账户状态",
                      "原平仓 UTC", "原净额 U", "固定入场新平仓 UTC", "固定入场新净额 U",
                      "固定入场改善 U", "连续账户平仓 UTC", "连续账户净额 U", "连续账户手续费 U",
                      "连续账户滑点与取整 U", "连续账户资金费收入 U", "连续账户余额 U"])
        for a, b, c in entry_changes(before["trades"], same["exits"], after["trades"]):
            t = a or c
            state = "保留" if a and c else "未开仓" if a else "新增"
            row = [date(t["entry"]), t["symbol"], "多" if t["direction"] == "long" else "空",
                   t["price"], t["q"], state]
            row += ([date(a["exit"]), a["net"], date(b["exit"]), b["net"], b["net"]-a["net"]]
                    if a else [None]*5)
            row += ([date(c["exit"]), c["net"], c["fees"], c["slip"], c["funded"], c["balance"]]
                    if c else [None]*6)
            out.writerow(round(x, 8) if type(x) is float else x for x in row)


def study(loader, output):
    history = {}
    fixed = {}
    scores = {}
    for year in (*TRAIN, RECENT, 2020):
        market, candidates = loader(year)
        books = {case: candidates[15 if case in ("late", "allShock") else 5] for case in CASES}
        policies = {name: dict.fromkeys(SIDES, name) for name in RULES}
        policies.update({name: dict(zip(SIDES, choices)) for name, choices in {**DIRECTION, **EXTRA}.items()})
        if history and year != 2020:
            if max(history) >= year:
                raise ValueError("训练与验证窗口不得交叠。")
            policies["rolling"] = learn(history)
        window = dict(start=market.start, end=market.end, fixed={}, sizing={}, paired={},
                      policies={k: [v[pair] for pair in SIDES] for k, v in policies.items()})
        fixed[year] = {}
        for name, mapping in policies.items():
            track = year == RECENT and name == "eth72"
            results = {k: simulate(market, books[k], k, mapping, monthly_report=track) for k in CASES}
            window["fixed"][name] = results
            fixed[year][name] = {k: {f: v for f, v in r.items() if f != "trades"} for k, r in results.items()}
        baseline = window["fixed"]["base"]
        if year in TRAIN:
            history[year] = training(market, books, baseline)
        compare_rules = {name: policies[name] for name in (*EXTRA, "rolling") if name in policies}
        window["paired"] = {k: compare(market, books[k], k, baseline[k], compare_rules) for k in DECISION}
        for name in ("base", "halfday", "mixed", "eth72", "blend"):
            window["sizing"][name] = {
                size: {k: simulate(market, books[k], k, policies[name], size,
                                   monthly_report=year == RECENT and name == "eth72" and size == "reinvest")
                       for k in CASES}
                for size in SIZES if size != "fixed"}
        if year == TRAIN[-1]:
            for group, names in (("main", RULES), ("direction", DIRECTION)):
                values = {k: score({y: fixed[y][k] for y in TRAIN}) for k in names}
                complete = [k for k, v in values.items() if v is not None]
                scores[group] = dict(scores=values, selected=max(complete, key=values.get) if complete else None)
            (output / "scores.json").write_text(json.dumps(scores, allow_nan=False), encoding="utf-8")
        path = output / f"returns-{year}.json"
        path.write_text(json.dumps(window, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        if year == RECENT:
            export_changes(window, output / "returns-trades.csv")
            series = {"fixed": window["fixed"]["eth72"], "reinvest": window["sizing"]["eth72"]["reinvest"]}
            monthly.export({k: {s: rs[k].get("monthly", rs[k]) for s, rs in series.items()}
                            for k in CASES}, output)
        print(year, path, flush=True)
        del market, candidates, books, window


def archive_loader(directory, legacy_python):
    def load(year):
        raw, data = execution_study.load(directory, year, legacy_python, build_books=opportunity_study.books)
        books = {lag: {s: group["multi"] for s, group in rows.items()} for lag, rows in data.items()}
        return execution_study.review_market(year, raw), books
    return load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--external-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    args = parser.parse_args()
    if not args.legacy_python:
        parser.error("请配置 ABU_LEGACY_PYTHON。")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    study(archive_loader(args.external_dir, args.legacy_python), args.output_dir)


if __name__ == "__main__":
    main()
