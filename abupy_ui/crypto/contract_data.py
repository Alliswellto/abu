"""Public OKX data for auditing executions on the two linear USDT swaps."""
import argparse
import json
import time
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path

from .candles import OKX, _bar, _okx_rows, public_get
from .evaluate_week import MINUTE, validate_minutes


PUBLIC = OKX.rsplit("/", 1)[0] + "/public"
EIGHT_HOURS = 480 * MINUTE
MARK_SOURCE = "OKX history-mark-price-candles 1m open at fundingTime"


def _request(url, pair, *, attempts=3, **params):
    for attempt in range(attempts):
        try:
            packet, stamp = public_get(url, dict(params, instId=pair))
            return _okx_rows(packet), stamp
        except (OSError, HTTPException, ValueError):
            if attempt + 1 == attempts:
                raise
            time.sleep(1 + attempt)


def _number(value, *, positive=False):
    try:
        if not isinstance(value, str):
            raise ValueError("OKX 未返回十进制字符串。")
        n = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("OKX 数值格式无效。") from exc
    if not n.is_finite() or (positive and n <= 0):
        raise ValueError("OKX 数值缺失或超出允许范围。")
    return value


def _instrument(pair, symbol, *, require_live=False):
    rows, stamp = _request(PUBLIC + "/instruments", pair, instType="SWAP", attempts=1 if require_live else 3)
    identity = dict(instId=pair, instType="SWAP", ctType="linear", ctValCcy=symbol, settleCcy="USDT")
    if len(rows) != 1 or any(rows[0].get(k) != v for k, v in identity.items()):
        raise ValueError("OKX 返回的 USDT 线性合约规格与标的不一致。")
    if require_live and rows[0].get("state") != "live":
        raise ValueError("OKX 合约当前未开放交易。")
    spec = dict(identity)
    for key in ("ctVal", "ctMult", "lotSz", "minSz", "tickSz"):
        spec[key] = _number(rows[0].get(key), positive=True)
    return spec, stamp


def _minutes(pair, start, end):
    bars = []
    cursor = end
    while cursor > start:
        rows, as_of = _request(OKX + "/history-candles", pair, bar="1m", after=cursor, limit=300)
        if not rows or any(len(row) != 9 for row in rows):
            raise ValueError("OKX 缺少历史成交分钟线。")
        for row in rows:
            t = int(row[0])
            if t >= cursor:
                raise ValueError("OKX 成交分钟线分页重复或越界。")
            if t >= start:
                bars.append(_bar(t, t + MINUTE, *row[1:6], closed=row[8] == "1" and t + MINUTE <= as_of))
        cursor = min(int(row[0]) for row in rows)
        if cursor > start:
            time.sleep(0.22)
    return validate_minutes(bars, start, end)


def _settlements(pair, start, end):
    rates = {}
    cursor = end
    while cursor > start:
        rows, as_of = _request(PUBLIC + "/funding-rate-history", pair, after=cursor, limit=400)
        if not rows:
            break
        for row in rows:
            t = int(row["fundingTime"])
            if t >= cursor:
                raise ValueError("OKX 资金费历史分页重复或越界。")
            if t < start:
                continue
            if row.get("instId") != pair or row.get("instType") != "SWAP" or t > as_of or t in rates:
                raise ValueError("OKX 历史资金费合约、结算时间或唯一性校验失败。")
            rates[t] = _number(row.get("realizedRate"))
        cursor = min(int(row["fundingTime"]) for row in rows)
        if cursor > start:
            time.sleep(0.22)
    # This execution study supports the BTC/ETH schedule verified in December 2026.
    # Refuse a changed schedule or gaps until the applicable cadence is established.
    first = (start + EIGHT_HOURS - 1) // EIGHT_HOURS * EIGHT_HOURS
    if set(range(first, end, EIGHT_HOURS)) != set(rates):
        raise ValueError("资金费历史有缺失，或该区间与已核实的 UTC 八小时结算时刻不符。")
    return sorted(rates.items())


def _settlement_mark(pair, timestamp, *, attempts=3):
    # The first mark in the minute is a public proxy for the settlement mark.
    # Its close, and the highs/lows after settlement, never enter the funding amount.
    rows, as_of = _request(OKX + "/history-mark-price-candles", pair, bar="1m",
                           after=timestamp + MINUTE, limit=1, attempts=attempts)
    if len(rows) != 1 or len(rows[0]) != 6:
        raise ValueError("OKX 缺少结算分钟的标记 K 线。")
    t, o, h, l, c, closed = rows[0]
    if int(t) != timestamp or closed != "1" or timestamp + MINUTE > as_of:
        raise ValueError("OKX 标记 K 线尚未收盘或与结算分钟不符。")
    _bar(timestamp, timestamp + MINUTE, o, h, l, c, 0, True)
    return _number(o, positive=True)


def forward_terms(symbol, now):
    """Read public contract size and schedule on demand before a simulated entry."""
    pair = f"{symbol}-USDT-SWAP"
    spec, instrument_as_of = _instrument(pair, symbol, require_live=True)
    rows, stamp = _request(PUBLIC + "/funding-rate", pair, attempts=1)
    if len(rows) != 1 or rows[0].get("instId") != pair or rows[0].get("instType") != "SWAP":
        raise ValueError("OKX 资金费日程与合约不符。")
    first = int(rows[0]["fundingTime"])
    following = int(rows[0]["nextFundingTime"])
    if (abs(instrument_as_of - now) > 30_000 or abs(stamp - now) > 30_000
            or first <= max(now, stamp) or first % MINUTE or following <= first or following % MINUTE):
        raise ValueError("合约快照或结算日程已过期。")
    return dict(instrument=spec, instrumentAsOf=instrument_as_of, termsAsOf=max(stamp, instrument_as_of),
                nextFundingTime=first, fundingInterval=following - first)


def forward_settlement(symbol, stamp):
    """Load precisely one published settlement. Never use a forecast for a delayed print."""
    pair = f"{symbol}-USDT-SWAP"
    rows, as_of = _request(PUBLIC + "/funding-rate-history", pair, after=stamp + 1, limit=1, attempts=1)
    if (len(rows) != 1 or rows[0].get("instId") != pair or rows[0].get("instType") != "SWAP"
            or int(rows[0]["fundingTime"]) != stamp or as_of < stamp + MINUTE):
        raise ValueError("等待结算费率与标记分钟收盘。")
    rate = _number(rows[0].get("realizedRate"))
    return dict(fundingTime=stamp, realizedRate=rate, markPrice=_settlement_mark(pair, stamp, attempts=1))


def load_contract_sample(symbol, start_ms, end_ms):
    """Return [start_ms, end_ms) closed trade minutes and settled funding.

    Include any required strategy warmup in start_ms. Instrument sizes and ticks
    are the public instrument snapshot at instrumentAsOf, not a historical snapshot.
    Bars use contracts for volume. Funding and instrument decimals retain API precision.
    """
    if symbol not in ("BTC", "ETH"):
        raise ValueError("合约复核支持 BTC 和 ETH。")
    if (type(start_ms) is not int or type(end_ms) is not int or start_ms % MINUTE or end_ms % MINUTE
            or not 0 < start_ms < end_ms <= time.time() * 1000):
        raise ValueError("请提供已经结束、按整分钟对齐的 UTC 采样窗口。")
    pair = symbol + "-USDT-SWAP"
    spec, stamp = _instrument(pair, symbol)
    funding = []
    for t, rate in _settlements(pair, start_ms, end_ms):
        mark = _settlement_mark(pair, t)
        funding.append(dict(fundingTime=t, realizedRate=rate, markPrice=mark))
        time.sleep(0.22)
    bars = _minutes(pair, start_ms, end_ms)
    return dict(symbol=symbol, instId=pair, start=start_ms, end=end_ms, source="OKX",
                instrumentAsOf=stamp, instrument=spec, bars=bars, funding=funding, markPriceSource=MARK_SOURCE)


def _midnight(value):
    return int(datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc).timestamp()) * 1000


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", required=True, choices=("BTC", "ETH"))
    parser.add_argument("--start", required=True, type=_midnight, help="含预热起始日，UTC YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=_midnight, help="不含结束日，UTC YYYY-MM-DD")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    sample = load_contract_sample(args.symbol, args.start, args.end)
    args.output.write_text(json.dumps(sample, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
