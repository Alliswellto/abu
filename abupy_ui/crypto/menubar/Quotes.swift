import Foundation

enum Market: String, CaseIterable {
    case perp, spot
    var instrumentType: String { self == .perp ? "SWAP" : "SPOT" }
    var name: String { self == .perp ? "USDT 永续" : "USDT 现货" }

    func instrument(_ coin: Coin) -> String {
        coin.rawValue + (self == .perp ? "-USDT-SWAP" : "-USDT")
    }
}

struct Coin: RawRepresentable, Hashable {
    let rawValue: String
    static let btc = Coin(rawValue: "BTC")!
    static let eth = Coin(rawValue: "ETH")!
    static let etc = Coin(rawValue: "ETC")!
    static let defaults: [Coin] = [.btc, .etc]

    init?(rawValue: String) {
        guard (1...16).contains(rawValue.utf8.count),
              rawValue.utf8.allSatisfy({ (65...90).contains($0) || (48...57).contains($0) })
        else { return nil }
        self.rawValue = rawValue
    }

    func price(_ value: Double) -> String {
        guard value.isFinite, value > 0 else { return "—" }
        let locale = Locale(identifier: "en_US")
        if self == .btc || self == .eth {
            return String(format: self == .btc ? "%.1f" : "%.2f", locale: locale, value)
        }
        // Keep at least five significant digits for inexpensive assets without widening the strip indefinitely.
        let places = max(2, 4 - Int(floor(log10(value))))
        if places > 12 { return String(format: "%.5g", value) }
        return String(format: "%.*f", locale: locale, places, value)
    }
}

struct Quote {
    let last: Double
    let open: Double?
    let time: Date
    let local: Bool

    init?(last: Double?, open: Double?, milliseconds: Int64?, local: Bool) {
        guard let last, last.isFinite, last > 0, let milliseconds, milliseconds > 0 else { return nil }
        self.last = last
        self.open = open.flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
        self.time = Date(timeIntervalSince1970: Double(milliseconds) / 1000)
        self.local = local
    }

    func fresh(_ now: Date) -> Bool {
        (-5..<15).contains(now.timeIntervalSince(time))
    }
}

enum Feed {
    static let localURL = URL(string: "http://127.0.0.1:8876/api/events?venue=okx&compact=1")!

    static func tickerURL(_ coin: Coin, market: Market) -> URL {
        URL(string: "https://openapi.okx.com/api/v5/market/ticker?instId=" + market.instrument(coin))!
    }

    private struct Tick: Decodable {
        let price: Double?
        let open: Double?
        let ts: Int64?
    }

    // A malformed row, or a different market in the same frame, must not hide a valid quote.
    private struct Field<T: Decodable>: Decodable {
        let value: T?
        init(from decoder: Decoder) { value = try? T(from: decoder) }
    }

    static func snapshot(_ line: String, market: Market, coins: [Coin] = Coin.defaults) -> [Coin: Quote] {
        typealias Frame = [String: Field<[String: Field<Tick>]>]
        guard line.hasPrefix("data:"),
              let frames = try? JSONDecoder().decode(Frame.self, from: Data(line.dropFirst(5).utf8)),
              let ticks = frames[market.rawValue]?.value else { return [:] }
        var quotes: [Coin: Quote] = [:]
        for coin in coins {
            if let tick = ticks[coin.rawValue]?.value {
                quotes[coin] = Quote(last: tick.price, open: tick.open, milliseconds: tick.ts, local: true)
            }
        }
        return quotes
    }

    private struct Response: Decodable {
        struct Row: Decodable {
            let instId, last, ts: String
            let open24h: String?
        }
        let code: String
        let data: [Row]
    }

    static func ticker(_ data: Data, coin: Coin, market: Market) -> Quote? {
        guard let result = try? JSONDecoder().decode(Response.self, from: data),
              result.code == "0", let row = result.data.first, row.instId == market.instrument(coin)
        else { return nil }
        return Quote(last: Double(row.last), open: row.open24h.flatMap(Double.init),
                     milliseconds: Int64(row.ts), local: false)
    }
}

struct QuoteBook {
    private var quotes: [Coin: Quote] = [:]
    subscript(coin: Coin) -> Quote? { quotes[coin] }

    mutating func merge(_ updates: [Coin: Quote], now: Date) {
        for (coin, quote) in updates where quote.fresh(now) {
            if let current = quotes[coin], current.time > quote.time && current.fresh(now) { continue }
            quotes[coin] = quote
        }
    }

    mutating func retain(_ coins: [Coin]) {
        quotes = quotes.filter { coins.contains($0.key) }
    }

    func title(now: Date, coins: [Coin] = Coin.defaults) -> String {
        coins.map { coin in
            let price = quotes[coin].flatMap { $0.fresh(now) ? coin.price($0.last) : nil }
            return coin.rawValue + " " + (price ?? "—")
        }.joined(separator: "   ")
    }
}
