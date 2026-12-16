import Foundation

enum CandlePeriod: String, CaseIterable {
    case one = "1m", five = "5m", fifteen = "15m", hour = "1H"

    var name: String { self == .hour ? "1 小时" : "\(Int(seconds) / 60) 分钟" }
    var seconds: TimeInterval {
        switch self {
        case .one: return 60
        case .five: return 300
        case .fifteen: return 900
        case .hour: return 3600
        }
    }
}

struct Candle: Equatable {
    let time: Date
    let open, high, low, close: Double
    let closed: Bool
}

struct CandleSeries {
    private struct Packet: Decodable {
        let code: String
        let data: [[String]]
    }

    private var bars: [Candle]
    private let period: CandlePeriod
    private let received: Date
    private var lastUpdate: Date

    static func url(_ coin: Coin, market: Market, period: CandlePeriod) -> URL {
        let pair = market.instrument(coin)
        return URL(string: "https://openapi.okx.com/api/v5/market/candles?instId=\(pair)&bar=\(period.rawValue)&limit=30")!
    }

    init?(_ data: Data, period: CandlePeriod, now: Date) {
        guard let packet = try? JSONDecoder().decode(Packet.self, from: data),
              packet.code == "0", !packet.data.isEmpty else { return nil }
        var values: [Candle] = []
        for row in packet.data {
            guard row.count == 9, let stamp = Int64(row[0]), stamp > 0,
                  stamp % (Int64(period.seconds) * 1000) == 0, ["0", "1"].contains(row[8]),
                  let o = Double(row[1]), let h = Double(row[2]), let l = Double(row[3]), let c = Double(row[4]),
                  [o,h,l,c].allSatisfy({ $0.isFinite && $0 > 0 }),
                  l <= min(o,c), h >= max(o,c) else { return nil }
            let time = Date(timeIntervalSince1970: Double(stamp) / 1000)
            let closed = row[8] == "1"
            guard time <= now, closed == (time.addingTimeInterval(period.seconds) <= now) else { return nil }
            values.append(Candle(time: time, open: o, high: h, low: l, close: c, closed: closed))
        }
        values.sort { $0.time < $1.time }
        for (a,b) in zip(values, values.dropFirst()) where b.time.timeIntervalSince(a.time) != period.seconds {
            return nil
        }
        guard let last = values.last, now.timeIntervalSince(last.time) < 2 * period.seconds else { return nil }
        bars = Array(values.suffix(30))
        self.period = period
        received = now
        lastUpdate = now
    }

    mutating func candles(quote: Quote?, now: Date) -> [Candle] {
        guard (0..<30).contains(now.timeIntervalSince(received)), let last = bars.last else { return [] }
        let end = last.time.addingTimeInterval(period.seconds)
        // An unfinished candle cannot be promoted to a confirmed close by the local clock.
        if last.closed { return now < end.addingTimeInterval(period.seconds) ? bars : [] }
        guard now < end else { return [] }
        if let quote, quote.fresh(now), quote.time >= lastUpdate, quote.time <= now, quote.time < end {
            bars[bars.count - 1] = Candle(time: last.time, open: last.open,
                                          high: max(last.high, quote.last), low: min(last.low, quote.last),
                                          close: quote.last, closed: false)
            lastUpdate = quote.time
        }
        return bars
    }
}

@MainActor
final class CandleStream {
    private var tasks: [Task<Void, Never>] = []
    private var series: [Coin: CandleSeries] = [:]

    private var activeMarket: Market?
    private var activePeriod: CandlePeriod?

    func start(_ market: Market, period: CandlePeriod, coins: [Coin] = Coin.defaults) {
        for task in tasks { task.cancel() }
        if market == activeMarket && period == activePeriod {
            series = series.filter { coins.contains($0.key) }
        } else {
            series.removeAll()
        }
        activeMarket = market
        activePeriod = period
        tasks = coins.map { coin in
            let url = CandleSeries.url(coin, market: market, period: period)
            let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
            return Task { [weak self] in
                while !Task.isCancelled {
                    let response = try? await URLSession.shared.data(for: request)
                    guard !Task.isCancelled, self != nil else { return }
                    let now = Date()
                    if let (data, result) = response, (result as? HTTPURLResponse)?.statusCode == 200 {
                        self?.series[coin] = CandleSeries(data, period: period, now: now)
                    }
                    let remaining = period.seconds - now.timeIntervalSince1970.truncatingRemainder(dividingBy: period.seconds)
                    let delay = min(12, remaining + 1)
                    try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                }
            }
        }
    }

    func candles(for coin: Coin, quote: Quote?, now: Date) -> [Candle] {
        series[coin]?.candles(quote: quote, now: now) ?? []
    }

    deinit { for task in tasks { task.cancel() } }
}
