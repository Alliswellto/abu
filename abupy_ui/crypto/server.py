"""Loopback HTTP interface for public quotes and the local paper account."""
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from .analysis import AnalysisService, selection
from .forward import ForwardTrial
from .dual_forward import DualForwardTrial
from .instruments import INSTRUMENTS, InstrumentQuotes, QuoteUnavailable
from .market import COINS
from .paper import TRADE_SYMBOLS

ASSETS = {"index.html", "style.css", "view.js", "feed.js", "paper.js", "paper.css", "live.js", "signals.js",
          "charts.js", "evaluation.js", "reports/2026-12-14.md", "reports/strategy-validation-2026-12-07.md",
          "reports/ump-audit-2026-12-07.md", "reports/dual90-2026-10-11.md",
          "reports/perpetual-2026-12-14.md", "reports/cost-study.md", "reports/cost-study.json",
          "chart-data.js", "lab.js", "swing-lab.js", "reports/swing-plan.md",
          "reports/timing-study.md", "reports/timing-plan.md", "reports/timing-study.json",
          "reports/refinement-plan.md", "reports/rotation-plan.md", "reports/confirmation-plan.md",
          "reports/cycle-plan.md", "reports/cycle-study.json", "reports/cycle-study.md",
          "reports/flow-plan.md", "reports/flow-study.json", "reports/flow-study.md",
          "reports/entry-plan.md", "reports/entry-cost-plan.md", "reports/entry-study.json", "reports/entry-study.md",
          "reports/regime-plan.md", "reports/trend-plan.md", "reports/validation-study.json",
          "reports/abu-study.md", "reports/abu-plan.md", "reports/abu-study.json",
          "reports/swing-study.md", "reports/swing-study.json"}
WEB_ROOT = Path(__file__).resolve().parent


class TerminalHandler(BaseHTTPRequestHandler):
    def allowed_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"localhost:{port}", f"127.0.0.1:{port}"}

    def send_body(self, status, body, media):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_body(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
                       "application/json; charset=utf-8")

    def do_GET(self):
        if not self.allowed_host():
            return self.send_error(403)
        parts = urlsplit(self.path)
        path = parts.path
        if path in ("/api/events", "/api/market"):
            params = parse_qs(parts.query)
            venue = params.get("venue", ["gate"])[0]
            if venue not in ("gate", "okx", "binance"):
                return self.send_error(400)
            feed = self.server.market_feed(venue)
            if path == "/api/events":
                return self.send_events(feed, compact=params.get("compact") == ["1"])
            return self.send_json(200, feed.snapshot()[1])
        if path == "/api/symbols":
            return self.send_json(200, {"symbols": COINS, "tradeSymbols": TRADE_SYMBOLS,
                                        "instruments": INSTRUMENTS})
        if path == "/api/instrument":
            symbols = parse_qs(parts.query, keep_blank_values=True).get("symbol", [])
            if len(symbols) != 1:
                return self.send_json(400, {"error": "请选择一个标的。"})
            try:
                quote = self.server.instruments.get(symbols[0])
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except QuoteUnavailable as exc:
                return self.send_json(502, {"error": str(exc)})
            return self.send_json(200, quote)
        if path == "/api/forward":
            return self.send_json(200, self.server.archived_trial())
        if path == "/api/dual-forward":
            return self.send_json(200, self.server.dual_forward.snapshot())
        if path == "/api/analysis":
            try:
                key = selection(parse_qs(parts.query, keep_blank_values=True))
                chart = self.server.analysis.chart(*key)
            except ValueError as exc:
                return self.send_json(400, {"error": str(exc)})
            except QuoteUnavailable as exc:
                return self.send_json(502, {"error": str(exc)})
            if key[-1] in ("native", "timing"):
                return self.send_json(200, chart)
            forward = self.server.dual_forward.snapshot() if key[-1] == "dual90" else self.server.archived_trial()
            return self.send_json(200, dict(chart, forward=forward))
        if path == "/api/account":
            return self.send_json(200, self.server.account.state())
        if path == "/api/live":
            return self.send_json(200, self.server.live.state())
        name = "index.html" if path == "/" else path[1:]
        if name not in ASSETS:
            return self.send_error(404)
        media = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.send_body(200, (WEB_ROOT / name).read_bytes(), media + "; charset=utf-8")

    def send_events(self, feed, compact=False):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.connection.settimeout(15)
        version = None
        try:
            while True:
                version, snapshot = feed.wait_event(version, compact=compact)
                if version is None:
                    return
                if snapshot is not None:
                    data = json.dumps(snapshot, separators=(",", ":"), allow_nan=False)
                    self.wfile.write(f"data: {data}\n\n".encode())
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (OSError, TimeoutError):
            return

    def do_POST(self):
        if not self.allowed_host():
            return self.send_error(403)
        if self.path not in ("/api/orders", "/api/live/orders", "/api/live/status"):
            return self.send_error(404)
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + self.headers["Host"]:
            return self.send_error(403)
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 < length <= 2048:
                return self.send_error(413)
            order = json.loads(self.rfile.read(length))
            if not isinstance(order, dict):
                raise ValueError("订单格式无效。")
            if self.path == "/api/live/orders":
                result = self.server.live.submit(order)
            elif self.path == "/api/live/status":
                result = self.server.live.refresh(order.get("id"))
            else:
                result = self.server.account.execute(order, self.quote)
        except (ValueError, UnicodeError) as exc:
            return self.send_json(400, {"error": str(exc)})
        self.send_json(200, result)

    def quote(self, market, symbol):
        return self.server.feed.snapshot()[1].get(market, {}).get(symbol)


class TerminalServer(ThreadingHTTPServer):
    def __init__(self, port, feed):
        self.feed = feed
        self._feeds = {}
        self.instruments = InstrumentQuotes()
        self.analysis = AnalysisService()
        self._feed_lock = Lock()
        super().__init__(("127.0.0.1", port), TerminalHandler)

    def market_feed(self, venue):
        if venue == "gate":
            return self.feed
        from .venue_feed import VenueFeed
        with self._feed_lock:
            if venue not in self._feeds:
                selected = VenueFeed(venue)
                selected.start()
                self._feeds[venue] = selected
            return self._feeds[venue]

    def archived_trial(self):
        return dict(self.forward.snapshot(), archived=True, profile="baseline", status="已封存 · 按最后一次采样估值")

    def start_forward(self):
        feed = self.market_feed("okx")
        self.dual_forward.start(self.analysis.chart, lambda: feed.quote("perp", "BTC"))

    def server_close(self):
        if hasattr(self, "dual_forward"):
            self.dual_forward.stop()
        super().server_close()
        for feed in self._feeds.values():
            feed.stop()


def create_server(port, feed, account, live=None):
    from .live import LiveOrders
    live = live if live is not None else LiveOrders(account.path)
    server = TerminalServer(port, feed)
    server.forward = ForwardTrial(account.path)
    server.dual_forward = DualForwardTrial(account.path)
    server.account = account
    server.live = live
    return server
