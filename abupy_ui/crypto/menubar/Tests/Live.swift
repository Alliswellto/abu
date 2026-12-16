import Foundation

// Public, read-only. Set ABU_CHECK_LOOPBACK=1 to also verify the running desktop server.
@main
struct LiveCheck {
    @MainActor
    static func main() async throws {
        let local = ProcessInfo.processInfo.environment["ABU_CHECK_LOOPBACK"] == "1" ? PriceStream() : nil
        let direct = PriceStream(localURL: URL(string: "http://127.0.0.1:1/")!)
        let localCoins: [Coin] = [.btc, .eth]
        let sol = Coin(rawValue: "SOL")!
        for market in Market.allCases {
            let catalog = try await Catalog.load(market)
            guard Coin.defaults.allSatisfy(catalog.contains), catalog.contains(sol), catalog.contains(.eth) else {
                print("交易对列表缺少 BTC、ETC、ETH 或 SOL")
                exit(1)
            }
            print("OK · \(market.name) · \(catalog.count) 个可搜索交易对")
            local?.start(market, coins: localCoins)
            direct.start(market)
            precondition(Coin.defaults.allSatisfy { direct.book[$0] == nil })
            var first = [Coin: Date]()
            for attempt in 1...60 {
                try await Task.sleep(nanoseconds: 300_000_000)
                let now = Date()
                for coin in localCoins where first[coin] == nil {
                    if let quote = local?.book[coin], quote.local { first[coin] = quote.time }
                }
                let pushed = local == nil || localCoins.allSatisfy { coin in
                    guard let a = local?.book[coin], let time = first[coin] else { return false }
                    return a.local && a.time > time && a.fresh(now)
                }
                let quoted = Coin.defaults.allSatisfy { coin in
                    guard let b = direct.book[coin] else { return false }
                    return !b.local && b.fresh(now)
                }
                if quoted && pushed { break }
                if attempt == 60 {
                    print("Missing BTC/ETC quotes", market.name, "local feed required", local != nil)
                    exit(1)
                }
            }
            let retained = direct.book[.etc]!.time
            direct.start(market, coins: [.etc, sol])
            precondition(direct.book[.btc] == nil && direct.book[.etc]?.time == retained)
            for attempt in 1...50 {
                try await Task.sleep(nanoseconds: 300_000_000)
                precondition(direct.book[.btc] == nil)
                if direct.book[sol]?.fresh(Date()) == true && direct.book[.etc]?.fresh(Date()) == true {
                    print("OK · \(market.name) · BTC / ETC → ETC / SOL · OKX" + (local == nil ? "" : " + ABU"))
                    break
                }
                if attempt == 50 {
                    print("Missing ETC/SOL quotes", market.name)
                    exit(1)
                }
            }
        }
    }
}
