"""Signed Binance spot and USDⓈ-M limit orders using local HMAC credentials."""
import hashlib
import hmac
import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .live_errors import Rejected, Uncertain
from .paper import TRADE_SYMBOLS


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(_NoRedirect())
_BASE = {"spot": "https://api.binance.com/api/v3", "perp": "https://fapi.binance.com/fapi/v1"}
_SIDE = {"buy": "BUY", "sell": "SELL", "open_long": "BUY", "close_long": "SELL",
         "open_short": "SELL", "close_short": "BUY"}
_UNCONFIRMED = "币安尚未确认委托状态，请按原编号查询。"
_REJECTIONS = {
    -1013: "价格、数量或最小成交额不符合交易规则",
    -1021: "请校准本机时间", -1022: "签名无效，请检查 HMAC 密钥",
    -1102: "必要参数无效", -1111: "价格或数量精度超出限制", -1121: "交易对无效",
    -2010: "撮合引擎拒单，请核对交易条件及余额", -2014: "API Key 格式无效",
    -2015: "请核对 API 权限、IP 白名单及凭证",
    -2018: "余额不足", -2019: "保证金不足", -2022: "仅减仓委托被拒",
    -2024: "持仓不足", -4004: "数量低于交易所下限", -4014: "价格不符合最小变动单位",
    -4023: "数量不符合交易步长", -4061: "持仓方向与账户模式不匹配",
    -4164: "委托金额低于交易所下限",
}


def configured():
    return bool(os.environ.get("BINANCE_API_KEY") and os.environ.get("BINANCE_API_SECRET"))


def _request(market, method, path, params, *, lookup_order=False):
    key = os.environ.get("BINANCE_API_KEY")
    secret = os.environ.get("BINANCE_API_SECRET")
    if not key or not secret:
        raise Rejected("本机尚未配置币安 HMAC API 凭证。")
    payload = urlencode(dict(params, timestamp=int(time.time() * 1000), recvWindow=5000))
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    signed = payload + "&signature=" + signature
    url = _BASE[market] + path
    data = None
    if method == "POST":
        data = signed.encode()
    else:
        url += "?" + signed
    request = Request(url, method=method, data=data, headers={
        "X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": "ABU-Trader/1.0",
    })
    try:
        try:
            with _opener.open(request, timeout=8) as response:
                packet = json.loads(response.read(65536))
        except HTTPError as error:
            with error:
                if not 400 <= error.code < 500:
                    raise Uncertain(_UNCONFIRMED) from None
                packet = json.loads(error.read(65536))
            code = packet.get("code") if isinstance(packet, dict) else None
            if type(code) is int:
                if lookup_order and code == -2013:
                    return None
                if code in _REJECTIONS and "duplicate" not in str(packet.get("msg", "")).lower():
                    raise Rejected(f"币安拒绝请求（{code}）：{_REJECTIONS[code]}。") from None
            raise Uncertain(_UNCONFIRMED) from None
    except (ValueError, OSError, HTTPException):
        raise Uncertain(_UNCONFIRMED) from None
    if not isinstance(packet, dict):
        raise Uncertain(_UNCONFIRMED)
    return packet


def _result(packet, symbol, client_id, status):
    order_id = packet.get("orderId")
    if (type(order_id) is not int or order_id <= 0 or packet.get("symbol") != symbol or
            packet.get("clientOrderId") != client_id or not isinstance(status, str) or
            not re.fullmatch(r"[A-Za-z_]{1,40}", status)):
        raise Uncertain(_UNCONFIRMED)
    return {"orderId": str(order_id), "clientId": client_id, "status": status}


def place(order, client_id):
    coin = order.get("symbol")
    if coin not in TRADE_SYMBOLS:
        raise Rejected("币安下单仅支持 BTC 和 ETH。")
    market, action = order["market"], order["action"]
    symbol = coin + "USDT"
    params = dict(symbol=symbol, side=_SIDE[action], type="LIMIT", timeInForce="GTC",
                  quantity=order["quantity"], price=order["price"], newClientOrderId=client_id,
                  newOrderRespType="ACK")
    if market == "perp":
        try:
            mode = _request(market, "GET", "/positionSide/dual", {}).get("dualSidePosition")
        except Uncertain:
            raise Rejected("未能读取币安合约持仓模式，委托尚未发送。") from None
        if type(mode) is not bool:
            raise Rejected("币安返回的合约持仓模式无效，委托尚未发送。")
        if mode:
            params["positionSide"] = action.split("_")[1].upper()
        else:
            params["positionSide"] = "BOTH"
            if action.startswith("close_"):
                params["reduceOnly"] = "true"
    packet = _request(market, "POST", "/order", params)
    return _result(packet, symbol, client_id, "submitted")


def lookup(order, client_id):
    symbol = order["symbol"] + "USDT"
    packet = _request(order["market"], "GET", "/order", {"symbol": symbol, "origClientOrderId": client_id},
                      lookup_order=True)
    if packet is None:
        return None
    return _result(packet, symbol, client_id, packet.get("status"))
