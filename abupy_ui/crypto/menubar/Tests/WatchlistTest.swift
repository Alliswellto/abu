import Foundation

@main
struct WatchlistTest {
    static func main() throws {
        let suite = "local.abupy.test." + UUID().uuidString
        let store = UserDefaults(suiteName: suite)!
        defer { store.removePersistentDomain(forName: suite) }
        var w = Watchlist(market: .perp, store: store)
        precondition(w.coins.map(\.rawValue) == ["BTC", "ETC"])
        precondition(w.toggle(.btc) && !w.toggle(.etc))
        precondition(w.coins == [.etc] && w.toggle(.eth) && w.toggle(.btc))
        precondition(w.coins == [.etc, .eth, .btc])
        w.moveFirst(.eth)
        precondition(w.coins == [.eth, .etc, .btc])
        precondition(Watchlist(market: .perp, store: store).coins == w.coins)
        precondition(Watchlist(market: .spot, store: store).coins == [.btc,.etc])
        let sol = Coin(rawValue: "SOL")!
        _ = w.toggle(sol)
        precondition(w.pageCount(size: 3) == 2)
        precondition(w.page(0, size: 3) == [.eth,.etc,.btc] && w.page(1, size: 3) == [sol])
        precondition(w.page(2, size: 3) == [.eth,.etc,.btc])
        w.reset()
        precondition(Watchlist(market: .perp, store: store).coins == Coin.defaults)
        precondition(Watchlist.sanitize(["BTC","ETH","BTC","./",""]) == [.btc, .eth])
        precondition(Watchlist.sanitize([]) == Coin.defaults)

        let json = #"{"code":"0","data":[{"instType":"SWAP","state":"live","instId":"BTC-USDT-SWAP"},{"instType":"SWAP","state":"live","instId":"ETC-USDT-SWAP"},{"instType":"SWAP","state":"live","instId":"ETH-USDT-SWAP"},{"instType":"SWAP","state":"live","instId":"ETH-USDT-SWAP"},{"instType":"SWAP","state":"live","instId":"XETH-USDT-SWAP"},{"instType":"SPOT","state":"live","instId":"SOL-USDT"},{"instType":"SWAP","state":"suspend","instId":"SUI-USDT-SWAP"},{"instType":"SWAP","state":"live","instId":"ABC-USD-SWAP"},{"instType":"SWAP","state":"live","instId":"BAD&-USDT-SWAP"}]}"#
        let data = Data(json.utf8)
        let catalog = Catalog.decode(data, market: .perp)!
        precondition(catalog.count == 4)
        precondition(Catalog.decode(data, market: .spot) == [sol])
        precondition(Catalog.decode(Data("{}".utf8), market: .perp) == nil)
        precondition(Catalog.decode(Data(#"{"code":"0","data":[]}"#.utf8), market: .spot) == nil)
        let search: (String) -> [Coin] = { w.matches($0, in: catalog) }
        precondition(search(" eth ").first == .eth)
        precondition(search("eTc/usdt") == [.etc] && search("ETCUSDT") == [.etc])
        precondition(search("ETC-USDT-SWAP") == [.etc] && search("以太经典") == [.etc])
        precondition(search("以太坊") == [.eth] && search("比特币") == [.btc])
        precondition(search("NONE").isEmpty && search("ETH-USD-SWAP").isEmpty)
        precondition(search("").prefix(2).elementsEqual(w.coins))
        precondition(w.matches("btc", in: [.etc]) == [.btc]) // selected even if no longer listed
        for path in CommandLine.arguments.dropFirst() {
            let market: Market = path.contains("spot") ? .spot : .perp
            let symbols = Catalog.decode(try Data(contentsOf: URL(fileURLWithPath: path)), market: market)!
            precondition(Coin.defaults.allSatisfy(symbols.contains) && symbols.contains(.eth))
            print("OK · \(market.name) \(symbols.count) 个可搜索交易对")
        }
        print("OK · 交易对过滤、搜索排序、默认选择、保存、分组、置顶和恢复")
    }
}
