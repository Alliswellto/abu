import Foundation

extension Coin {
    // Display and search hints only. The exchange instrument ID is always authoritative.
    private static let names = [
        "BTC": "比特币", "ETC": "以太经典", "ETH": "以太坊", "DOGE": "狗狗币",
        "SOL": "索拉纳", "XRP": "瑞波币", "LTC": "莱特币", "ADA": "艾达币",
        "BNB": "币安币", "OKB": "欧易币", "DOT": "波卡", "BCH": "比特币现金",
        "TRX": "波场", "AVAX": "雪崩", "LINK": "Chainlink", "SHIB": "柴犬币",
        "MU": "美光", "NVDA": "英伟达", "TSLA": "特斯拉", "SNDK": "闪迪"
    ]
    var displayName: String { Self.names[rawValue] ?? "" }
}

struct Watchlist {
    let market: Market
    private let store: UserDefaults
    private(set) var coins: [Coin]
    private var key: String { "watchlist." + market.rawValue }

    init(market: Market, store: UserDefaults = .standard) {
        self.market = market
        self.store = store
        coins = Self.sanitize(store.stringArray(forKey: "watchlist." + market.rawValue) ?? [])
    }

    static func sanitize(_ codes: [String]) -> [Coin] {
        var seen = Set<Coin>()
        let unique = codes.compactMap(Coin.init(rawValue:)).filter { seen.insert($0).inserted }
        return unique.isEmpty ? Coin.defaults : unique
    }

    @discardableResult
    mutating func toggle(_ coin: Coin) -> Bool {
        if let index = coins.firstIndex(of: coin) {
            guard coins.count > 1 else { return false }
            coins.remove(at: index)
        } else {
            coins.append(coin)
        }
        save()
        return true
    }

    mutating func moveFirst(_ coin: Coin) {
        guard let index = coins.firstIndex(of: coin), index > 0 else { return }
        coins.remove(at: index)
        coins.insert(coin, at: 0)
        save()
    }

    mutating func reset() {
        coins = Coin.defaults
        store.removeObject(forKey: key)
    }

    private func save() { store.set(coins.map(\.rawValue), forKey: key) }

    func pageCount(size: Int) -> Int { (coins.count + size - 1) / size }

    func page(_ index: Int, size: Int) -> [Coin] {
        let start = (index % pageCount(size: size)) * size
        return Array(coins.dropFirst(start).prefix(size))
    }

    func matches(_ text: String, in catalog: [Coin]) -> [Coin] {
        let selected = Set(coins)
        let all = coins + catalog.filter { !selected.contains($0) }
        let query = text.uppercased().filter { !$0.isWhitespace }
        guard !query.isEmpty else { return all }
        let compact = query.filter { !"-/_".contains($0) }
        guard !compact.isEmpty else { return [] }
        func rank(_ coin: Coin) -> Int? {
            let code = coin.rawValue
            if code == query || code+"USDT" == compact ||
                (market == .perp && code+"USDTSWAP" == compact) { return 0 }
            if coin.displayName.uppercased() == query { return 1 }
            if code.hasPrefix(query) { return 2 }
            if coin.displayName.uppercased().contains(query) || code.contains(query) { return 3 }
            return nil
        }
        return all.compactMap { coin in rank(coin).map { ($0, coin) } }
            .sorted { ($0.0, $0.1.rawValue) < ($1.0, $1.1.rawValue) }.map { $0.1 }
    }
}

enum Catalog {
    private struct Response: Decodable {
        struct Row: Decodable {
            let instType, state, instId: String
        }
        let code: String
        let data: [Row]
    }

    static func decode(_ data: Data, market: Market) -> [Coin]? {
        guard let response = try? JSONDecoder().decode(Response.self, from: data),
              response.code == "0" else { return nil }
        let suffix = market == .perp ? "-USDT-SWAP" : "-USDT"
        var seen = Set<Coin>()
        let coins = response.data.compactMap { row -> Coin? in
            guard row.instType == market.instrumentType, row.state == "live",
                  row.instId.hasSuffix(suffix),
                  let coin = Coin(rawValue: String(row.instId.dropLast(suffix.count))),
                  seen.insert(coin).inserted else { return nil }
            return coin
        }
        return coins.isEmpty ? nil : coins
    }

    static func load(_ market: Market) async throws -> [Coin] {
        let url = URL(string: "https://openapi.okx.com/api/v5/public/instruments?instType=" + market.instrumentType)!
        let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200, let coins = decode(data, market: market)
        else { throw URLError(.badServerResponse) }
        return coins
    }

    static func saved(_ market: Market) -> [Coin] {
        let codes = UserDefaults.standard.stringArray(forKey: "catalog." + market.rawValue)
        return Watchlist.sanitize(codes ?? ["BTC","ETC","ETH","SOL","XRP","DOGE","ADA","LTC","OKB","BNB","SUI"])
    }

    static func save(_ coins: [Coin], market: Market) {
        UserDefaults.standard.set(coins.map(\.rawValue), forKey: "catalog." + market.rawValue)
    }
}
