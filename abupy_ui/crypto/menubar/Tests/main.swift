import Foundation

precondition(Coin.defaults == [.btc, .etc] && Coin.etc != .eth)
precondition(Market.spot.instrumentType == "SPOT" && Market.perp.instrumentType == "SWAP")
for code in ["", "btc", " ABC", "a1", " BTC ", "BTC-USDT", "T/USDT", "A&B", "A?B", "K", "BTC\n",
             "𝙰", "ABCDEFGHIJKLMNOPQ"] {
    precondition(Coin(rawValue: code) == nil)
}
for code in ["A", "1INCH", "1000SATS", "ABCDEFGHIJKLMNOP"] {
    precondition(Coin(rawValue: code)?.rawValue == code)
}
let sol = Coin(rawValue: "SOL")!
let pepe = Coin(rawValue: "PEPE")!
precondition(Feed.tickerURL(.etc, market: .perp).query == "instId=ETC-USDT-SWAP")
precondition(CandleSeries.url(pepe, market: .spot, period: .five).query == "instId=PEPE-USDT&bar=5m&limit=30")
precondition(pepe.price(0.000012345) == "0.000012345")
precondition(pepe.price(1.2345e-14).hasPrefix("1.2345e"))
precondition(Coin.etc.price(12.345) == "12.345")

let now = Date(timeIntervalSince1970: 1_800_000_000)
let line = #"data: {"perp":{"BTC":{"price":65432.1,"open":64000,"ts":1800000000000,"closed":[]},"ETH":{"price":2012.34,"open":2100,"ts":1799999999000},"ETC":{"price":12.345,"open":12,"ts":1800000000000},"SOL":{"price":123.56,"ts":1800000000000}},"spot":{"BTC":{"price":65430,"open":64990,"ts":1800000000000}}}"#
let values = Feed.snapshot(line, market: .perp)
precondition(values.count == 2)
precondition(values[.btc]?.last == 65432.1 && values[.etc]?.last == 12.345)
let selected: [Coin] = [sol, .eth]
let custom = Feed.snapshot(line, market: .perp, coins: selected)
precondition(custom.count == 2 && custom[sol]?.last == 123.56 && custom[.eth]?.last == 2012.34)
precondition(Feed.snapshot(line, market: .perp, coins: [pepe]).isEmpty)
precondition(Feed.snapshot(line, market: .spot)[.btc]?.last == 65430)
precondition(Feed.snapshot(": ping", market: .perp).isEmpty)
let partial = #"data: {"spot":[],"perp":{"BTC":{"price":-1,"ts":1800000000000},"ETH":{"price":123.45,"ts":1800000000000},"SOL":{"price":"bad"},"ETC":null}}"#
let valid = Feed.snapshot(partial, market: .perp, coins: [.btc, .etc, .eth, sol])
precondition(valid.count == 1 && valid[.eth]?.last == 123.45)

let ticker = Data(#"{"code":"0","data":[{"instId":"ETH-USDT-SWAP","last":"2011.1","open24h":"2100","ts":"1800000000100"}]}"#.utf8)
precondition(Feed.ticker(ticker, coin: .eth, market: .perp)?.last == 2011.1)
precondition(Feed.ticker(ticker, coin: .btc, market: .perp) == nil)
precondition(Feed.ticker(ticker, coin: .etc, market: .perp) == nil)
precondition(Feed.ticker(ticker, coin: .eth, market: .spot) == nil)
precondition(Feed.ticker(Data("{}".utf8), coin: .eth, market: .perp) == nil)
var book = QuoteBook()
book.merge(values, now: now)
book.merge(custom, now: now)
precondition(book.title(now: now) == "BTC 65,432.1   ETC 12.345")
precondition(book.title(now: now, coins: selected) == "SOL 123.56   ETH 2,012.34")
precondition(book.title(now: now.addingTimeInterval(14), coins: selected).hasSuffix("ETH —"))
precondition(book.title(now: now.addingTimeInterval(15)) == "BTC —   ETC —")
book.merge([.btc: custom[.eth]!], now: now)
precondition(book[.btc]?.last == 65432.1)
let future = line.replacingOccurrences(of: "1800000000000", with: "1800004000000")
book.merge(Feed.snapshot(future, market: .spot), now: now)
precondition(book[.btc]?.last == 65432.1)
book.retain([sol, .etc])
precondition(book[.etc]?.last == 12.345 && book[sol]?.last == 123.56)
precondition(book[.btc] == nil && book[.eth] == nil)
print("OK · 自选行情解析、市场隔离、时序、过期、选中顺序和小额价格")
testCandles()
