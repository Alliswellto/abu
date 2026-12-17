"""ETH forward comparison. Consume the existing public feed, never request or submit orders."""
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D

import numpy as np

from . import eth_box_study as box, eth_execution_study as core, eth_signal_screen as screen
from . import eth_carry, execution as ex, opportunity_study
from .binance_paper_account import BinancePaperAccount
from .eth_regime_study import conservative_signals, distance_ok
from .timing import FIVE, MINUTE

POLICIES = {
    "mid": ("核心突破", "遇到波段阻挡在 1D 减半，否则在 1.25D 减半。计划风险 3%。"),
    "combined": ("三项合用", "同时测试动态风险、突破后少减仓与急跌修复。信号同时出现时优先核心。"),
    "adaptive": ("动态风险", "只参考核心账户的已平重叠单。过去一年至少 6 笔且复合亏损时，重叠信号风险降至 1.5%。"),
    "cross": ("突破后少减仓", "前方 1D 内有已确认波段阻挡时，突破后在 1D 先平四分之一，其余同核心。"),
    "regime": ("急跌修复观察", "保留核心优先，只观察急跌后收复均线和前区间低点的多单，补充单风险 1.5%，最长 72 小时。"),
}

# Later comparisons use independent ledgers without changing the original five.
TRIALS = dict(POLICIES,
              runner=("突破留仓", "沿用三项合用的入场、风险和目标价。突破单首次只平四分之一，急跌修复单仍减半。"),
              carry=("费差回踩", "跟随三项合用。仅在两期资金费差、ETH 相对强势和均线回踩均确认时补多，计划风险 1.5%。"))


def latest(market, values, trend, end):
    """Calculate only the current boundary, retaining past touches for the risk tag."""
    n = values.shape[1]
    if n < 640 or values.shape[0] != 6 or trend.shape != (2,n//3) or end != market.origin+n*FIVE:
        raise ValueError("ETH 预热行情或已收盘指标未对齐。")
    # The offline screen expects an execution window after the signal. Reserve
    # shape only, with NaNs. Only events through end can affect the current bar.
    v = np.pad(values, ((0,0),(0,3-n%3)), constant_values=np.nan)
    t = np.pad(trend, ((0,0),(0,1)), constant_values=np.nan)
    signals = opportunity_study.signals(market.origin, v, t, 5)["multi"]
    events = [core.annotate(market,e) for e in signals if e["time"] == end]
    if events:
        window = replace(market, start=end-240*MINUTE, end=end)
        boxes = [e for e in screen._books(window,v,t,"base")["box"] if e["time"] <= end]
        events = box.tag(window,events,boxes)
    extra = [e for e in conservative_signals(market.origin,values,trend,5) if e["time"] == end]
    return events, extra


def trim_quarters(event):
    return 1 if event["obstacle"] else 2


def plans(events, extra, closed, *, runner=False):
    """All candidates use identical observations. Only mid's closed positions inform risk."""
    history = [dict(exit=t["exitTime"],accountPct=100*t["netPnl"]/t["initialEquity"])
               for t in closed if t["detail"].get("overlap")]
    out = {k:[] for k in POLICIES}
    if runner:
        out["runner"] = []
    for key, orders in out.items():
        for e in events or (extra if key in ("regime","combined","runner") else []):
            if e["source"] == "flush":
                decision = dict(action="normal",risk=.015,quarters=2,targetR=1.)
                detail = dict(overlap=False,reason="ETH 放量急跌后，收复 MA5 与此前 48 小时收盘低点，止损距离小于 8%，再触及信号高点。"
                              "独立观察补充多单，风险上限 1.5%，1D 减半，最长 72 小时。")
            else:
                rule = "adaptive" if key in ("adaptive","combined","runner") else "mid"
                tagged = box._instructions(e,rule,history)
                _, settings, _ = core.policy("mid")("ETH",tagged)
                cut = trim_quarters(e) if key in ("cross","combined") else 2
                if key == "runner":
                    cut = 1
                decision = dict(action="normal",risk=.015 if tagged["reduced"] else .03,
                                quarters=cut,targetR=float(settings.target_r))
                why = (f"前方已确认波段价 {e['barrier']:.2f}，首个目标 1D。" if e["obstacle"]
                       else "前方 1D 内未见已确认阻挡，首个目标 1.25D。")
                detail = dict(overlap=bool(e["overlap"]),barrier=e["barrier"],confirmed=e.get("confirmed"),
                              reason="BTC、ETH 同向，ETH 放量突破且快慢均线确认。"+why+
                              ("先平四分之一。" if cut == 1 else "先平一半。")+box._explain(rule,tagged))
            orders.append(dict(e, symbol="ETH", validUntil=e["time"]+FIVE, decision=decision,detail=detail))
    return out


def safe_flush(event, ref):
    return distance_ok(event,event["level"]) and distance_ok(event,ref)


class EthAccount(BinancePaperAccount):
    def _open(self,state,key,event,quote):
        if event["source"] in ("flush","carry") and not safe_flush(event,quote["ask"]):
            return
        super()._open(state,key,event,quote)


    @staticmethod
    def _settings(symbol,event):
        d = event["decision"]
        if symbol != "ETH" or d["quarters"] not in (1,2) or d["targetR"] not in (1,1.25):
            raise ValueError("ETH 退出规则无效。")
        hold = 72 if event["direction"] == "short" or event["source"] == "flush" else 24
        return hold, ex.Management(reinvest=True,quarters=d["quarters"],target_r=D(str(d["targetR"])))

    def _reduce(self,state,pos,quote):
        # Like the minute replay, do not reduce on the entry minute or final minute.
        minute = quote["bookTs"] // MINUTE
        if minute <= pos["entryTime"] // MINUTE or quote["ts"] >= pos["holdUntil"]-MINUTE:
            return
        super()._reduce(state,pos,quote)
        if pos["protectedAt"]:
            pos["protectFrom"] = (quote["ts"]//MINUTE+1)*MINUTE
            pos["stopPrice"] = pos["initialStop"]

    def _manage(self,state,quote,*,new_book,new_mark):
        pos = state["position"]
        if new_book and "protectFrom" in pos and quote["bookTs"] >= pos["protectFrom"]:
            pos["stopPrice"] = float(pos["entryPrice"])
            del pos["protectFrom"]
        super()._manage(state,quote,new_book=new_book,new_mark=new_mark)

    def _close(self,state,pos,quote,reason):
        if reason == "floor" and "protectFrom" in pos:
            reason = "stop"
        super()._close(state,pos,quote,reason)


class EthTrial:
    """No historical fills. Retain unique completed-bar checks even when no order qualifies."""
    def __init__(self,directory,started,specs):
        directory.mkdir(parents=True,exist_ok=True)
        self.lock = threading.RLock()
        self.start = started
        self.accounts = {k:EthAccount(directory/(k+".sqlite3"),started,{"ETH":specs["ETH"]})
                         for k in TRIALS}
        self.results = {k:account.snapshot() for k,account in self.accounts.items()}
        self.orders = {}
        self.db = directory/"checks.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS checks (boundary INTEGER PRIMARY KEY, plans TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS carry_signals (boundary INTEGER PRIMARY KEY)")
            self.last_carry = db.execute("SELECT MAX(boundary) FROM carry_signals").fetchone()[0]
            self.checks, self.last = db.execute("SELECT COUNT(*),MAX(boundary) FROM checks").fetchone()
        self.carry_status = "等待已结算费率"
        self.status = "正在检查已收盘行情"
        self.error = ""

    def check(self,boundary,events,extra,*,carry=None,carry_status="等待已结算费率"):
        if boundary%FIVE or any(e["time"] != boundary for e in events+extra):
            raise ValueError("信号时间与收盘时间不符。")
        with self.lock:
            if self.last is not None and boundary <= self.last:
                self.status = "本轮已检查，等待下一根收盘线"
                return
            orders = plans(events,extra,self.results["mid"]["trades"],runner=True) if boundary >= self.start else {}
            if carry and (carry["time"] != boundary or carry["source"] != "carry"):
                raise ValueError("费差补单时间或类型不匹配。")
            accept = bool(orders and carry and (self.last_carry is None or
                                                boundary >= self.last_carry + eth_carry.PERIOD))
            if orders:
                orders["carry"] = orders["combined"] or ([carry] if accept else [])
            with closing(sqlite3.connect(self.db)) as db, db:
                if accept:
                    db.execute("INSERT INTO carry_signals VALUES (?)",(boundary,))
                db.execute("INSERT INTO checks VALUES (?,?)",
                           (boundary,json.dumps(orders,ensure_ascii=False,allow_nan=False)))
            if accept:
                self.last_carry = boundary
            if self.last_carry and boundary < self.last_carry + eth_carry.PERIOD:
                carry_status += " · 费差信号已记录，8 小时内不重复"
            self.carry_status = carry_status
            self.last, self.orders = boundary, orders
            self.checks += 1
            self.status = ("启动前收盘线仅用于预热" if boundary < self.start else
                           "已发现候选，等待后续报价" if any(orders.values()) else "已检查收盘线，尚无新信号")

    def pause(self,message):
        with self.lock:
            self.orders = {}
            self.status = message

    def observe(self,quotes,funding,now,specs=None):
        with self.lock:
            errors = []
            for key,account in self.accounts.items():
                try:
                    if specs:
                        account.specs = {"ETH":specs["ETH"]}
                    self.results[key] = account.observe(quotes,self.orders.get(key,[]),funding,now)
                except Exception as error:
                    errors.append(f"{key} 记账异常 {error}")
            self.error = "，".join(errors)
            if errors:
                raise RuntimeError(self.error)

    def snapshot(self):
        with self.lock:
            order = ("mid","combined","runner","carry","adaptive","cross","regime")
            return dict(accounts={k:dict(self.results[k],label=TRIALS[k][0],description=TRIALS[k][1])
                                  for k in order},checks=self.checks,signalBoundary=self.last,
                        signalStatus=self.error or self.status,carryStatus=self.carry_status,startedProcessAt=self.start,
                        updatedAt=min((r["updatedAt"] or 0 for r in self.results.values()),default=0))
