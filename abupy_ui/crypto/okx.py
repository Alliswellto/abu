"""OKX API v5 authenticated limit orders. Spot size is in coins, swap size in contracts."""
import base64
import hmac
import json
import os
import re
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .live_errors import Rejected, Uncertain


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(_NoRedirect())
HOSTS = {"global": "openapi.okx.com", "us": "us.okx.com", "au": "us.okx.com", "eu": "eea.okx.com"}
CREDENTIALS = ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")
ORDER_PATH = "/api/v5/trade/order"
UNKNOWN = "暂时无法确认 OKX 订单状态，请按原订单编号查询。"
SIDES = {"buy": "buy", "sell": "sell", "open_long": "buy", "close_long": "sell",
         "open_short": "sell", "close_short": "buy"}


def _host():
    return HOSTS.get(os.environ.get("OKX_REGION", "global").lower())


def configured():
    return bool(_host() and all(os.environ.get(name) for name in CREDENTIALS))


def _request(method, path, payload=None):
    if not configured():
        raise Rejected("请检查 OKX 账户地区及服务端 API 凭证配置。")
    key, secret, passphrase = (os.environ[name] for name in CREDENTIALS)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    signed = (timestamp + method + path).encode() + (body or b"")
    signature = base64.b64encode(hmac.digest(secret.encode(), signed, "sha256")).decode()
    headers = {"OK-ACCESS-KEY": key, "OK-ACCESS-PASSPHRASE": passphrase, "OK-ACCESS-SIGN": signature,
               "OK-ACCESS-TIMESTAMP": timestamp, "Content-Type": "application/json",
               "User-Agent": "ABU-Crypto/1", "Accept": "application/json"}
    request = Request("https://" + _host() + path, data=body, headers=headers, method=method)
    try:
        try:
            response = _opener.open(request, timeout=8)
        except HTTPError as error:
            # Only explicit OKX errors are conclusive. Never follow a redirect.
            if not 400 <= error.code < 500:
                error.close()
                raise Uncertain(UNKNOWN) from None
            response = error
        with response:
            status = response.status
            result = json.loads(response.read(65536))
    except (OSError, HTTPException, ValueError):
        raise Uncertain(UNKNOWN) from None
    if not isinstance(result, dict) or not isinstance(result.get("code"), str):
        raise Uncertain(UNKNOWN)
    if status != 200 and result["code"] == "0":
        raise Uncertain(UNKNOWN)
    return result


def _error(code):
    # A duplicate ID can mean that this client order already exists. Internal
    # errors and API/matching-engine timeouts cannot establish its outcome.
    if not isinstance(code, str) or not re.fullmatch(r"5[0-9]{4}(?:_[0-9]{1,4})?", code):
        raise Uncertain(UNKNOWN)
    ambiguous = {"50001", "50004", "50013", "50026", "50042", "50071", "51011", "51016", "51149"}
    if code.split("_", 1)[0] in ambiguous:
        raise Uncertain(UNKNOWN)
    raise Rejected(f"OKX 拒绝了请求（错误码 {code}）。")


def _row(result):
    data = result.get("data")
    return data[0] if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) else {}


def _instrument(order, client_id):
    if not isinstance(client_id, str) or not re.fullmatch(r"[a-zA-Z0-9]{1,32}", client_id):
        raise Rejected("OKX 客户订单编号无效。")
    market, coin = order["market"], order["symbol"]
    if market not in ("spot", "perp") or coin not in ("BTC", "ETH"):
        raise Rejected("OKX 交易品种无效。")
    return coin + ("-USDT" if market == "spot" else "-USDT-SWAP")


def _swap_position(action):
    try:
        result = _request("GET", "/api/v5/account/config")
    except Uncertain:
        # Only the configuration GET could have reached OKX.
        raise Rejected("未能读取 OKX 持仓模式，此订单未提交。") from None
    if result["code"] != "0":
        _error(result["code"])
    config = _row(result)
    mode = config.get("posMode")
    if mode == "long_short_mode":
        return {"posSide": action.split("_")[1]}
    if mode != "net_mode":
        raise Rejected("无法识别 OKX 账户的持仓模式，此订单未提交。")
    if action.startswith("close_"):
        # OKX documents net-mode reduceOnly for futures and multi-currency accounts.
        if config.get("acctLv") not in ("2", "3"):
            raise Rejected("当前 OKX 账户模式不支持本终端的单向只减仓限价单。")
        return {"posSide": "net", "reduceOnly": True}
    return {"posSide": "net"}


def _accepted(row, client_id):
    if (row.get("clOrdId") != client_id or not isinstance(row.get("ordId"), str)
            or not re.fullmatch(r"[0-9]{1,32}", row["ordId"])):
        raise Uncertain(UNKNOWN)
    return {"orderId": row["ordId"], "clientId": client_id}


def place(order, client_id):
    inst_id = _instrument(order, client_id)
    spot = order["market"] == "spot"
    action = order["action"]
    if action not in SIDES or spot != (action in ("buy", "sell")):
        raise Rejected("OKX 交易方向与市场不匹配。")
    payload = {"instId": inst_id, "tdMode": "cash" if spot else "cross",
               "side": SIDES[action], "ordType": "limit", "px": order["price"],
               "sz": order["quantity"], "clOrdId": client_id}
    if not spot:
        payload.update(_swap_position(action))
    result = _request("POST", ORDER_PATH, payload)
    row = _row(result)
    code = row.get("sCode")
    if code is not None and code != "0":
        _error(code)
    if result["code"] != "0":
        _error(result["code"])
    if code != "0":
        raise Uncertain(UNKNOWN)
    return dict(_accepted(row, client_id), status="submitted")


def lookup(order, client_id):
    inst_id = _instrument(order, client_id)
    query = urlencode({"instId": inst_id, "clOrdId": client_id})
    result = _request("GET", ORDER_PATH + "?" + query)
    if result["code"] == "51603":
        return None
    if result["code"] != "0":
        _error(result["code"])
    row = _row(result)
    state = row.get("state")
    if (row.get("instId") != inst_id or not isinstance(state, str)
            or not re.fullmatch(r"[a-z_]{1,32}", state)):
        raise Uncertain(UNKNOWN)
    return dict(_accepted(row, client_id), status=state)
