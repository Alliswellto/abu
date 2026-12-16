import Foundation

func testCandles() {
    let opening = Date(timeIntervalSince1970: 1_800_000_000)
    let now = opening.addingTimeInterval(20)
    func row(_ offset: Int, _ period: CandlePeriod = .one) -> [String] {
        let t = opening.addingTimeInterval(Double(offset) * period.seconds)
        return [String(Int64(t.timeIntervalSince1970) * 1000), "100", "101", "99", "100.5",
                "2", "0.1", "10", offset < 0 ? "1" : "0"]
    }
    func series(_ rows: [[String]], _ period: CandlePeriod = .one, code: String = "0") -> CandleSeries? {
        let data = try! JSONSerialization.data(withJSONObject: ["code": code, "data": rows])
        return CandleSeries(data, period: period, now: now)
    }
    func quote(_ price: Double, after seconds: Double) -> Quote {
        Quote(last: price, open: nil, milliseconds: Int64((now.timeIntervalSince1970 + seconds) * 1000), local: true)!
    }
    precondition(CandlePeriod.allCases.map { $0.seconds } == [60, 300, 900, 3600])
    for period in CandlePeriod.allCases {
        let url = CandleSeries.url(.btc, market: .perp, period: period)
        precondition(url.query == "instId=BTC-USDT-SWAP&bar=\(period.rawValue)&limit=30")
        var chart = series((0...32).map { row(-$0, period) }, period)!
        let bars = chart.candles(quote: nil, now: now)
        precondition(bars.count == 30 && bars.last?.time == opening)
        precondition(bars.first?.time == opening.addingTimeInterval(-29 * period.seconds))
        precondition(bars.dropLast().allSatisfy { $0.closed } && !bars.last!.closed)
    }
    precondition(CandleSeries.url(.eth, market: .spot, period: .hour).query == "instId=ETH-USDT&bar=1H&limit=30")
    for invalid in [[], [row(1)], [row(-2)], [row(-2), row(0)], [row(0), row(0)], [["bad"]]] {
        precondition(series(invalid) == nil)
    }
    precondition(series([row(0)], code: "500") == nil)
    for (index, value) in [(0,"1800000000001"), (1,"0"), (2,"100.1"), (3,"105"), (4,"nan"), (8,"1"), (8,"x")] {
        var bad = row(0)
        bad[index] = value
        precondition(series([bad]) == nil)
    }

    var chart = series([row(0), row(-1)])!
    let first = chart.candles(quote: nil, now: now)
    let later = now.addingTimeInterval(4)
    let high = chart.candles(quote: quote(105, after: 2), now: later)
    precondition(high.first == first.first && high.last?.high == 105 && high.last?.close == 105)
    let low = chart.candles(quote: quote(95, after: 3), now: later)
    precondition(low.last == Candle(time: opening, open: 100, high: 105, low: 95, close: 95, closed: false))
    for invalid in [quote(200, after: 1), quote(201, after: 10), quote(202, after: -25)] {
        precondition(chart.candles(quote: invalid, now: later) == low)
    }
    precondition(chart.candles(quote: quote(200, after: 4), now: now.addingTimeInterval(19)) == low)
    precondition(chart.candles(quote: quote(200, after: 31), now: now.addingTimeInterval(31)).isEmpty)
    var closed = series([row(-1)])!
    let confirmed = closed.candles(quote: quote(200, after: 2), now: later)
    precondition(confirmed.count == 1 && confirmed.last?.closed == true && confirmed.last?.close == 100.5)
    let nearEnd = opening.addingTimeInterval(58)
    let single = try! JSONSerialization.data(withJSONObject: ["code": "0", "data": [row(0)]])
    var boundary = CandleSeries(single, period: .one, now: nearEnd)!
    precondition(boundary.candles(quote: quote(150, after: 40), now: opening.addingTimeInterval(60)).isEmpty)
    print("OK · K 线排序、周期、缺口、过期、实时价格与收盘边界")
}
