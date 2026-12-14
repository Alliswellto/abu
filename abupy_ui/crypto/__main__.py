import argparse
import getpass
import os
import sys
from pathlib import Path

from .market import MarketFeed
from .paper import Account
from .server import create_server


def main():
    parser = argparse.ArgumentParser(description="ABU 数字货币行情、实盘与模拟交易")
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parents[2] / ".abu-crypto.sqlite3")
    parser.add_argument("--connect", choices=("okx", "binance"), nargs="+", default=[],
                        help="在终端隐藏输入指定交易所的 API 凭证，仅在当前进程使用")
    args = parser.parse_args()
    credentials = {"binance": ("BINANCE_API_KEY", "BINANCE_API_SECRET"),
                   "okx": ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE")}
    for venue in args.connect:
        for name in credentials[venue]:
            if not os.environ.get(name):
                if not sys.stdin.isatty():
                    parser.error("请在交互式本机终端输入凭证，或先配置相应环境变量。")
                value = getpass.getpass(f"{name}（隐藏输入）: ")
                if not value.strip():
                    parser.error(f"{name} 不能为空")
                os.environ[name] = value.strip()
    feed = MarketFeed()
    with create_server(args.port, feed, Account(args.db)) as server:
        print(f"ABU 数字资产交易台 http://127.0.0.1:{server.server_port}", flush=True)
        feed.start()
        server.start_forward()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            feed.stop()


if __name__ == "__main__":
    main()
