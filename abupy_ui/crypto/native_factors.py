"""Read-only adapter between the original ABU runtime and the perpetual simulator."""
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from .dual_strategy import FIVE, MINUTE

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = Path(__file__).with_name("reports") / "abu-training.json"
SNAPSHOT_HASH = "e7fcf54096a2e483fc7a47121efdcb62ae751a5d8f73eff0301efedfcbcfa8fa"
LOG = logging.getLogger(__name__)
PERIOD = 30 * MINUTE
WARMUP = 34
MIN_TRAINING = 30
FLAGS = {"breakLong": "向上突破", "breakShort": "向下突破",
         "maCrossLong": "双均线金叉", "maCrossShort": "双均线死叉（卖出因子转为空向观察）"}


def legacy_job(module, payload, executable, timeout=240):
    """Run only a bundled worker. Neither exchange credentials nor account objects are inputs."""
    if module not in ("_factor_legacy", "_ump_legacy", "_exit_legacy"):
        raise ValueError("未知的 ABU 工作模块。")
    if not executable:
        raise RuntimeError("未指定原版 ABU 的 Python 环境。")
    with tempfile.TemporaryDirectory(prefix="abu-factor-") as d:
        tmp = Path(d)
        req, res = tmp / "request.json", tmp / "output.json"
        req.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        env = {k: os.environ[k] for k in ("PATH","LANG","LC_ALL","SYSTEMROOT","TMPDIR") if k in os.environ}
        env.update(HOME=d, MPLCONFIGDIR=str(tmp/"mpl"), MPLBACKEND="Agg", PYTHONNOUSERSITE="1",
                   OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", OMP_NUM_THREADS="1")
        subprocess.run([str(executable), "-B", "-m", "abupy_ui.crypto." + module, str(req), str(res)],
                       cwd=ROOT, env=env, check=True, stdout=sys.stderr, timeout=timeout)
        return json.loads(res.read_text(encoding="utf-8"))


def original(series, executable, timeout=240):
    result = legacy_job("_factor_legacy", dict(series=series, xd=20, fast=5, slow=20), executable, timeout)
    for key, bars in series.items():
        if [b["end"] for b in bars] != [r["time"] for r in result["series"][key]]:
            raise ValueError("ABU 原版结果与已收盘行情边界不一致。")
    return result


def candidate(row, close, family="union"):
    """Route actual ABU triggers and outputs. There is no substitute when an indicator is missing."""
    triggers = [k for k in FLAGS if row[k] and (family == "union" or k.startswith(family))]
    sides = {key.endswith("Long") for key in triggers}
    if len(sides) != 1:
        return None
    d = 1 if sides.pop() else -1
    required = [row[k] for k in ("atr", "maFast", "maSlow", "macdHist", "rsi")]
    if any(v is None or not math.isfinite(v) for v in required) or row["atr"] <= 0:
        return None
    atr, fast, slow, hist, rsi = required
    blocks = []
    if d * (fast - slow) <= 0:
        blocks.append("快慢均线排列未确认方向")
    if d * hist <= 0:
        blocks.append("MACD 柱未确认方向")
    if d * (rsi - 50) >= 25:
        blocks.append("RSI 已进入该方向的极端区间")
    reasons = ["ABU 原版触发 · " + "、".join(FLAGS[k] for k in triggers),
               f"MA5 {fast:.7g}，MA20 {slow:.7g}，MACD 柱 {hist:.6g}",
               f"RSI14 {rsi:.2f}，ATR14 {atr:.6g}"]
    return dict(t=row["time"]-FIVE, time=row["time"], direction="long" if d > 0 else "short",
                score=len(triggers), price=close, atr=atr, triggers=triggers, confirmed=not blocks,
                reasons=reasons, blocks=blocks,
                features=[atr/close, d*(fast-slow)/atr, d*hist/atr, d*(rsi-50)])


def events(bars, rows, start, end, family="union"):
    return [point for b, row in zip(bars[WARMUP:], rows[WARMUP:]) if start <= row["time"] < end
            for point in [candidate(row, b["c"], family)] if point]


def training_rows(signals, trades):
    inputs = {(coin,event["time"]):event["features"] for coin, group in signals.items() for event in group}
    return [dict(features=inputs[t["symbol"], t["entryTime"]], exitTime=t["exitTime"], win=int(t["netPnl"] > 0))
            for t in trades if t["exitReason"] != "window_end"]


def judge(history, points, start, executable, timeout=240):
    if any(t["exitTime"] > start for t in history) or any(p["time"] < start for p in points):
        raise ValueError("主裁训练与复核时间交叠。")
    labels = [t["win"] for t in history]
    if len(history) < MIN_TRAINING or len(set(labels)) < 2:
        return dict(enabled=False, trained=len(history), blocked=[False]*len(points), veto=[], training=[])
    panel = dict(trainFeatures=[t["features"] for t in history], trainLabels=labels,
                 testFeatures=[p["features"] for p in points])
    result = legacy_job("_ump_legacy", {"panel": panel}, executable, timeout)
    fitted = result["results"]["panel"]
    if len(points) != len(fitted["clusters"]):
        raise ValueError("主裁返回记录数与候选数不一致。")
    return dict(enabled=True, trained=len(history), training=fitted["training"], veto=fitted["veto"],
                sklearn=result.get("sklearn"), clusters=fitted["clusters"],
                blocked=[cid in fitted["veto"] for cid in fitted["clusters"]])


def _unavailable(reason, in_scope=True):
    return dict(native=dict(inScope=in_scope, available=False, note=reason, trained=0, enabled=False, ma=[]),
                evaluation=None, latest=None, signals=[], diagnostics=[])


def frozen_training():
    data = SNAPSHOT.read_text(encoding="utf-8")
    if hashlib.sha256(data.encode()).hexdigest() != SNAPSHOT_HASH:
        raise ValueError("主裁训练样本与已复核版本不符。")
    return data


def chart(bars, key):
    """Only opt-in chart observations. No order, ledger or forward path."""
    if key[0] not in ("BTC", "ETH") or key[1:] != ("okx", "perp", "30m"):
        return _unavailable("原版因子仅支持 OKX 的 BTC 或 ETH 永续合约 30 分钟图。可使用公开行情，无需绑定账户。", False)
    executable = os.getenv("ABU_LEGACY_PYTHON")
    if not executable:
        return _unavailable("原版 ABU 环境未配置。启动时请设置 ABU_LEGACY_PYTHON，历史结果可在策略实验室查看。")
    closed = [b for b in bars if b["closed"]]
    if len(closed) <= WARMUP:
        return _unavailable("原版因子至少需要 35 根已收盘的半小时线。")
    try:
        return _observations(executable, frozen_training(), json.dumps(closed, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        LOG.warning("Cannot compute original ABU observations for %s: %s", key, exc)
        return _unavailable("原版因子计算不可用，请检查运行环境、主裁样本及 K 线连续性。")


@lru_cache(maxsize=4)
def _observations(executable, snapshot_json, candles_json):
    # Changes to the unfinished candle must not retrain the model or repaint the last closed candle.
    snapshot, bars = json.loads(snapshot_json), json.loads(candles_json)
    start = snapshot["asOf"]
    if bars[-1]["end"] < start:
        return _unavailable("当前行情早于主裁训练截止时间，已停用标记。")
    data = original({"chart": bars}, executable, timeout=8)
    rows = data["series"]["chart"]
    raw = events(bars, rows, start, bars[-1]["end"] + 1)
    passed = [e for e in raw if e["confirmed"]]
    result = judge(snapshot["history"], passed, start, executable, timeout=8)
    signals, diagnostics = [], []
    for event in adjudicate(raw, result):
        point = {k: event[k] for k in ("time", "direction", "price", "score", "reasons")}
        point["t"] = event["time"] - PERIOD
        if event["blocks"]:
            diagnostics.append(dict(point, type="blocked", policyPassed=False, blockedReasons=event["blocks"]))
        else:
            signals.append(dict(point, type="watch"))
    status = (f"主裁训练 {result['trained']} 笔" if result["enabled"] else "主裁未启用")
    note = (f"ABU {data['runtime']['abupy']} · 30 分钟收盘确认 · {status} · 观察 {len(signals)} 处，"
            f"拦截 {len(diagnostics)} 处。按当前窗口重算，仅供研究，不触发交易。")
    ma = [dict(t=b["t"], fast=r["maFast"], slow=r["maSlow"]) for b, r in zip(bars, rows)]
    return dict(native=dict(inScope=True, available=True, note=note, ma=ma, trained=result["trained"],
                            enabled=result["enabled"]), signals=signals, diagnostics=diagnostics,
                latest=None, evaluation=None)


def adjudicate(raw, result):
    """Attach the same reasons to the chart and historical fills, in prediction order."""
    vetoes = iter(result["blocked"])
    clusters = iter(result.get("clusters", []))
    groups = {g["cluster"]: g for g in result["training"]}
    for event in raw:
        reasons, blocks = list(event["reasons"]), list(event["blocks"])
        if not blocks:
            reasons.append("均线、MACD 方向一致，RSI 未触及设定的极端区间。")
            blocked = next(vetoes)
            group = groups.get(next(clusters, None))
            if group:
                reasons.append(f"主裁同组训练样本 {group['count']} 笔，其中 {group['losses']} 笔未盈利。")
            if blocked:
                blocks.append("同组未盈利占比超过 65%，ABU 主裁否决。")
            else:
                reasons.append("ABU 主裁未否决。" if result["enabled"] else "训练样本不足，主裁未启用。")
        yield dict(event, reasons=reasons, blocks=blocks)
