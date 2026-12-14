"""Five-minute entry research. No market or order connections."""
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from math import isfinite

from .dual_strategy import FIVE, SIGNS
from .evaluate_week import aggregate_five, validate_minutes
from .strategy import ROUND_TRIP_COST
from .timing import FIFTEEN, aggregate, indicators


Candidate = namedtuple("Candidate", "event features reclaim pullback boundary vwap volume rsi trend")


def inputs(samples, executable):
    five = {s: aggregate_five(validate_minutes(x["bars"], x["start"], x["end"]))
            for s, x in samples.items()}
    if set(five) != {"BTC", "ETH"} or [b["end"] for b in five["BTC"]] != [b["end"] for b in five["ETH"]]:
        raise ValueError("需要时间对齐的 BTC、ETH 样本。")
    fifteen = {s: aggregate(rows, FIFTEEN) for s, rows in five.items()}
    with ThreadPoolExecutor(max_workers=2) as pool:
        quick = pool.submit(indicators, five, FIVE, executable)
        slow = pool.submit(indicators, fifteen, FIFTEEN, executable)
        fast, medium = quick.result(), slow.result()
    return five, fast["series"], medium["series"], fast["runtime"]


def points(symbol, five, fast, medium, start, end):
    """Yield pairs of ex-ante long/short orders. Neither side uses its execution bar."""
    rows = five[symbol]
    other = five["ETH" if symbol == "BTC" else "BTC"]
    trend = {r["time"]: r for r in medium[symbol]}
    for i in range(48, len(rows)):
        b = rows[i]
        t, close = b["end"], b["c"]
        if not start <= t < end:
            continue
        row = fast[symbol][i]
        atr = row["atr"]
        if not atr or atr / close < ROUND_TRIP_COST:
            continue
        k = t - t % FIFTEEN
        slow, prior = trend.get(k), trend.get(k-3*FIFTEEN)
        if not slow or not prior or not slow["atr"] or not prior["maSlow"]:
            continue
        if row["time"] != t or other[i]["end"] != t:
            raise ValueError("特征与收盘时间不匹配。")
        if any(r[f] is None for r in (row, slow) for f in ("rsi", "macdHist", "maFast", "maSlow")):
            continue
        recent = rows[i-20:i]
        high, low = max(x["h"] for x in recent), min(x["l"] for x in recent)
        volume = sum(x["v"] for x in recent)
        if volume <= 0:
            continue
        vwap = sum(x["v"] * (x["c"]+x["l"]+x["h"])/3 for x in recent) / volume
        ratio = b["v"] * 20 / volume
        dist = (slow["maFast"] - slow["maSlow"]) / slow["atr"]
        slope = (slow["maSlow"] - prior["maSlow"]) / slow["atr"]
        returns = [(close - rows[i-n]["c"]) / atr for n in (1, 3, 12, 48)]
        spread = [(close / rows[i-n]["c"] - other[i]["c"] / other[i-n]["c"])*close/atr
                  for n in (1, 3, 12)]
        factors = [dist, slope, (row["maFast"]-row["maSlow"])/atr,
                   row["rsi"]-50, slow["rsi"]-50, row["macdHist"]/atr,
                   slow["macdHist"]/slow["atr"], (close-vwap)/atr,
                   (2*close-b["h"]-b["l"])/atr, *returns, *spread]
        base = [int(symbol == "ETH"), atr/close, slow["atr"]/atr, (b["h"]-b["l"])/atr,
                ratio, (high-low)/atr]
        pair = []
        for side, d in SIGNS.items():
            level = close + d * .15 * atr
            boundary = low if d > 0 else high
            extreme = b["l"] if d > 0 else b["h"]
            swept = d*(extreme-boundary) < 0 < d*(close-boundary)
            pullback = d*dist > 0 and d*slope > 0 and d*(extreme-vwap) < 0 < d*(close-vwap)
            features = base + [d, d*(close-boundary)/atr, int(swept), int(pullback)] + [d*x for x in factors]
            if not all(map(isfinite, features)) or level <= 0:
                raise ValueError("入场特征无效。")
            event = dict(time=t, t=t-FIVE, price=close, direction=side, atr=atr, level=level, score=1)
            pair.append(Candidate(event, features, swept, pullback, boundary, vwap, ratio, row["rsi"], dist))
        yield pair


def fit(batches):
    from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingRegressor
    from threadpoolctl import threadpool_limits
    features, targets = [], []
    cutoff = 0
    for batch in batches:
        if batch["start"] < cutoff or batch["end"] <= batch["start"] or not batch["rows"]:
            raise ValueError("训练区间无效或有重叠。")
        cutoff = batch["end"]
        for stamp, row, target in batch["rows"]:
            if not batch["start"] <= stamp <= cutoff - 12*FIVE:
                raise ValueError("训练标签超出训练期。")
            features.append(row)
            targets.append(target)
    if not targets:
        raise ValueError("没有有效训练样本。")
    boost = HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=12, min_samples_leaf=60,
                                          learning_rate=.07, l2_regularization=10,
                                          early_stopping=False, random_state=17)
    forest = ExtraTreesRegressor(n_estimators=80, min_samples_leaf=20, max_features=.7, random_state=17)
    with threadpool_limits(limits=1):
        boost.fit(features, targets)
        forest.fit(features, targets)
    return cutoff, boost, forest


def predict(model, features, start):
    from threadpoolctl import threadpool_limits
    cutoff, boost, forest = model
    if start < cutoff:
        raise ValueError("模型不能用于训练结束前的回放。")
    if not features:
        return []
    with threadpool_limits(limits=1):
        return (boost.predict(features) + forest.predict(features)) / 2


def choose(pair, scores, key):
    if key == "model":
        if (len(scores) != 2 or not all(map(isfinite, scores)) or
                max(scores) <= 0 or scores[0] == scores[1]):
            return None
        i = int(scores[1] > scores[0])
        candidate = pair[i]
        reason = (f"按 700 U 估计触发后净额，多 {scores[0]:+.2f}、空 {scores[1]:+.2f} U。"
                  "选择正值中较高的一侧。估计可能有误。")
    else:
        valid = [x for x in pair if getattr(x, key)]
        if len(valid) != 1:
            return None
        candidate = valid[0]
        reason = (f"刺穿前 20 根边界 {candidate.boundary:.8g} 后收回。" if key == "reclaim" else
                  f"15 分钟均线同向，回踩前 20 根成交量加权均价 {candidate.vwap:.8g} 后收回。")
    event = candidate.event
    return dict(event, reasons=[
        reason,
        f"5 分钟收盘 {event['price']:.8g}，RSI14 为 {candidate.rsi:.1f}，成交量为前 20 根均值的 {candidate.volume:.2f} 倍。",
        f"15 分钟 MA5 与 MA20 之差为 {candidate.trend:+.2f} 倍同期 ATR。",
        f"5 分钟 ATR14 为 {event['atr']:.7g}，下个 5 分钟内首次触及 {event['level']:.8g} 入场。"])


def generate(model, five, fast, medium, start, end):
    from .timing import setups
    rules = {k: {} for k in ("model", "baseline", "reclaim", "pullback")}
    for s in five:
        rules["baseline"][s] = list(setups(five[s], fast[s], medium[s]))
        pairs = list(points(s, five, fast, medium, start, end))
        predictions = predict(model, [x.features for pair in pairs for x in pair], start)
        for key in ("model", "reclaim", "pullback"):
            rules[key][s] = [event for i, pair in enumerate(pairs)
                             if (event := choose(pair, predictions[2*i:2*i+2], key))]
    return rules
