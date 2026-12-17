"""Continuous public-market paper trials of frozen round-12 noG and ETH rules.

No API keys, signed requests or exchange orders. Executions use observed quotes;
closed historical candles warm indicators only and never create past fills.
"""
import argparse
import fcntl
import hashlib
import json
import logging
import os
import signal
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from . import ensemble_study as ens, execution as ex, opportunity_study
from .entry_points import inputs
from .binance_public import elapsed_seconds
from . import eth_carry, eth_forward
from .timing import FIVE, MINUTE

LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
POLICY = "noG"


def latest_core(market, data, boundary):
    """NaN shape padding exposes no incomplete 15m indicator or future price."""
    book = {}
    for symbol, (values, fast, slow) in data.items():
        pad = (-values.shape[1]) % 3
        signal_values = np.pad(values, ((0, 0), (0, pad)), constant_values=np.nan)
        trend = np.pad(slow[[1, 2]], ((0, 0), (0, int(pad > 0))), constant_values=np.nan)
        raw = opportunity_study.signals(market.origin, signal_values, trend, 5)["multi"]
        events = [dict(e, source="core", score=3) for e in raw if e["time"] == boundary]
        for event in events:
            features, context = ens.describe(market, symbol, event, values, fast, slow, 5)
            event.update(features=features, context=context)
        book[symbol] = events
    return book


def eligible_plans(book, *, started_at, now):
    return [dict(e, symbol=s, validUntil=e["time"] + FIVE)
            for s, events in book.items() for e in events
            if started_at <= e["time"] <= now < e["time"] + FIVE and e.get("decision") is not None]


class EnsembleSignals:
    def __init__(self, training, legacy_python):
        raw = Path(training).read_bytes()
        self.training_sha256 = hashlib.sha256(raw).hexdigest()
        history = json.loads(raw)
        if [b["year"] for b in history] != list(ens.TRAIN):
            raise ValueError("需要冻结的 2021–2024 年训练样本。")
        self.models = ens.fit(history)
        self.legacy_python = legacy_python

    def generate(self, packet):
        origin, end = packet["origin"], packet["end"]
        samples = {s: dict(bars=bars, start=origin, end=end)
                   for s, bars in packet["bars"].items()}
        five, fast, medium, runtime = inputs(samples, self.legacy_python)
        data = ens.aligned(five, fast, medium)
        coins = {}
        for s, bars in packet["bars"].items():
            raw = np.array([[b[k] for b in bars] for k in ("o", "h", "l", "c", "v")])
            coins[s] = ex.Coin(raw, raw[:4], {}, packet["specs"][s])
        # Feature-only view: levels() slices strictly before entry. No fake candle
        # is appended, and this view is never passed to the execution simulator.
        market = ex.Market(origin, origin, end + MINUTE, coins)
        book = latest_core(market, data, end)
        ens.predict(book, self.models, end)
        for s, events in book.items():
            for e in events:
                e["decision"] = ens.decide(s, e, POLICY)
        return book, runtime, market, data["ETH"]


class Runner:
    def __init__(self, directory, training, legacy_python):
        from .binance_public import BinancePublicFeed
        from .binance_paper_account import BinancePaperAccount
        self.directory = directory
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.feed = BinancePublicFeed(cooldown_path=directory / "api-cooldown.json")
        self.signals = EnsembleSignals(training, legacy_python)
        self.packet = None
        specs_path = directory / "market-specs.json"
        if specs_path.exists():
            cached = json.loads(specs_path.read_text())
            specs = {symbol: {key: Decimal(value) for key, value in fields.items()}
                     for symbol, fields in cached.items()}
        else:
            LOG.info("Loading Binance eight-day candle warmup")
            self.packet = self.feed.history()
            specs = self.packet["specs"]
            specs_path.write_text(json.dumps(specs, default=str))
        started = int(time.time() * 1000)
        self.server_clock = (started, elapsed_seconds())
        self.clock_ready = False
        self.account = BinancePaperAccount(directory / "account.sqlite3", started, specs)
        self.eth = eth_forward.EthTrial(directory / "eth-v1", started, specs)
        self.session_start = started
        self.plans = []
        self.funding = {s: [] for s in ("BTC", "ETH")}
        self.info = dict(policy=POLICY, strategy="第十二轮 · 分场景降仓与延长",
                         venue="binance", market="USDT perpetual", mode="本地前向模拟 · 真实行情",
                         trainingSha256=self.signals.training_sha256,
                         startedProcessAt=int(time.time()*1000), signalBoundary=None,
                         signalStatus="正在计算首轮信号", marketStatus="等待新鲜报价",
                         fundingStatus="等待已结算资金费", quotes={}, samplingSeconds=10,
                         limitation="按采样时买卖价模拟，采样间或休眠期间的触价可能遗漏；不会补造历史成交。")
        self.last_result = self.account.snapshot()
        self.save()

    def exchange_now(self):
        with self.lock:
            stamp, observed = self.server_clock
        return stamp + int((elapsed_seconds() - observed) * 1000)

    def snapshot(self):
        with self.lock:
            return dict(self.last_result, **self.info)

    def eth_snapshot(self):
        with self.lock:
            shared = {k:self.info[k] for k in ("marketStatus","fundingStatus","quotes","samplingSeconds",
                      "lastMarketAt","apiRetryAt","limitation") if k in self.info}
        return dict(self.eth.snapshot(), venue="Binance", **shared)

    def save(self):
        for directory, snapshot in ((self.directory, self.snapshot),
                                    (self.directory / "eth-v1", self.eth_snapshot)):
            try:
                raw = json.dumps(snapshot(),ensure_ascii=False,allow_nan=False,indent=2)
                tmp = directory / "status.json.tmp"
                tmp.write_text(raw,encoding="utf-8")
                tmp.replace(directory / "status.json")
            except (OSError, ValueError, TypeError):
                LOG.exception("Cannot save dashboard snapshot in %s", directory)

    def signal_worker(self):
        last = None
        packet = self.packet
        while not self.stop.is_set():
            try:
                if packet is None or last is not None:
                    packet = self.feed.history()
                if packet["end"] != last:
                    book, runtime, market, eth_data = self.signals.generate(packet)
                    # Calibrated exchange clock at completion, rather than request time,
                    # prevents accepting a plan that expired during calculation.
                    now = self.exchange_now()
                    plans = eligible_plans(book, started_at=self.session_start, now=now) if self.clock_ready else []
                    with self.lock:
                        self.plans = plans
                        self.account.specs = packet["specs"]
                        (self.directory / "market-specs.json").write_text(json.dumps(packet["specs"], default=str))
                        self.info.update(signalBoundary=packet["end"], signalStatus="已按收盘线检查 · 等待触发" if not plans
                                         else f"已观察 {len(plans)} 个候选 · 等待后续报价", factorRuntime=runtime)
                    last = packet["end"]
                    LOG.info("Signal boundary %s, eligible candidates %s", last, len(plans))
                    try:
                        v, _, slow = eth_data
                        events, extra = eth_forward.latest(market, v, slow[[1,2]], last)
                        with self.lock:
                            funding = self.funding
                        try:
                            carry, status = eth_carry.latest(market.origin,v,slow[[1,2]],last,funding)
                        except Exception:
                            LOG.exception("ETH funding screen unavailable")
                            carry, status = None, "费差检查异常，本轮仅运行原策略"
                        self.eth.check(last,events,extra,carry=carry,carry_status=status)
                        LOG.info("ETH comparison %s, core %s, recovery %s",last,len(events),len(extra))
                    except Exception as error:
                        self.eth.pause(f"信号检查暂停：{error}")
                        LOG.exception("ETH signal comparison failed")
                self.stop.wait(max(2, (FIVE - self.exchange_now() % FIVE) / 1000 + 2))
            except Exception as error:
                if hasattr(error, "retry_at_ms"):
                    LOG.warning("Signal requests cooling down: %s", error)
                else:
                    LOG.exception("Signal update failed")
                self.eth.pause(f"信号检查暂停：{error}")
                with self.lock:
                    self.plans = []
                    self.info.update(signalStatus=f"信号更新暂停：{error}")
                self.stop.wait(60 if hasattr(error, "retry_at_ms") else 15)

    def funding_worker(self):
        while not self.stop.is_set():
            try:
                # Re-query the account's full forward lifetime so a published
                # settlement arriving late is applied exactly once by the ledger.
                since = min(self.account.snapshot()["startedAt"],
                            *(a["startedAt"] for a in self.eth.snapshot()["accounts"].values()))
                until = self.exchange_now()
                # Warm up two completed settlement intervals for the spread
                # screen. Ledger payments still require an actual open position.
                since = min(since, until - 2*eth_carry.PERIOD - FIVE)
                rows = self.feed.funding_since(since, until)
                with self.lock:
                    self.funding = rows
                    self.info["fundingStatus"] = "已核对真实结算费率"
            except Exception as error:
                if hasattr(error, "retry_at_ms"):
                    LOG.warning("Funding requests cooling down: %s", error)
                else:
                    LOG.exception("Settled funding unavailable")
                with self.lock:
                    self.info["fundingStatus"] = f"资金费待补记：{error}"
            self.stop.wait(60)

    def quote_worker(self):
        while not self.stop.is_set():
            delay = 10
            try:
                packet = self.feed.quote_snapshot()
                with self.lock:
                    self.server_clock = (packet["now"], elapsed_seconds())
                    self.clock_ready = True
                    plans = list(self.plans)
                    funding = dict(self.funding)
                result = self.account.observe(packet["quotes"], plans, funding, packet["now"])
                try:
                    self.eth.observe(packet["quotes"],funding,packet["now"],self.account.specs)
                except Exception:
                    LOG.exception("ETH comparison accounting failed")
                with self.lock:
                    self.last_result = result
                    self.info.pop("apiRetryAt", None)
                    self.info.update(marketStatus="币安实时行情已连接", quotes=packet["quotes"],
                                     lastMarketAt=packet["now"])
                self.save()
            except Exception as error:
                if hasattr(error, "retry_at_ms"):
                    LOG.warning("Quote requests cooling down: %s", error)
                else:
                    LOG.exception("Quote observation paused")
                with self.lock:
                    self.info["marketStatus"] = f"行情暂停：{error}"
                    if hasattr(error, "retry_at_ms"):
                        self.info["apiRetryAt"] = error.retry_at_ms
                        delay = 60
                self.save()
            self.stop.wait(delay)

    def run(self, port):
        runner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/eth":
                    self.send_response(302)
                    self.send_header("Location","/eth/")
                    self.end_headers()
                    return
                if self.path in ("/api/status","/eth/api/status"):
                    snapshot = runner.eth_snapshot() if self.path.startswith("/eth/") else runner.snapshot()
                    payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode()
                    kind = "application/json; charset=utf-8"
                elif self.path in ("/eth/", "/eth/index.html"):
                    payload = Path(__file__).with_name("eth-forward.html").read_bytes()
                    kind = "text/html; charset=utf-8"
                elif self.path in ("/", "/index.html"):
                    payload = Path(__file__).with_name("binance-forward.html").read_bytes()
                    kind = "text/html; charset=utf-8"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
            server.timeout = 1
            workers = [threading.Thread(target=task, daemon=True, name=task.__name__)
                       for task in (self.signal_worker, self.funding_worker, self.quote_worker)]
            for worker in workers:
                worker.start()
            LOG.info("Binance paper dashboard http://127.0.0.1:%s", port)
            while not self.stop.is_set():
                server.handle_request()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / ".abu-binance-paper")
    parser.add_argument("--training", type=Path)
    parser.add_argument("--legacy-python", default=os.environ.get("ABU_LEGACY_PYTHON"))
    parser.add_argument("--port", type=int, default=8877)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Held for the entire lifetime, including initial indicator/model loading.
    with (args.directory / "runner.lock").open("w") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        guard.write(str(os.getpid()))
        guard.flush()
        runner = Runner(args.directory, args.training or args.directory / "training.json", args.legacy_python)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: runner.stop.set())
        runner.run(args.port)


if __name__ == "__main__":
    main()
