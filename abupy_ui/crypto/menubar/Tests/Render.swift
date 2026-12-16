import AppKit

// Renders only our views. Does not capture the desktop or read other apps.
@main
struct ChartPreview {
    @MainActor
    static func save(_ view: NSView, name: String, dark: Bool) throws {
        let size = view.bounds.size
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2),
            pixelsHigh: Int(size.height * 2), bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
            isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        bitmap.size = size
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        NSAppearance(named: dark ? .darkAqua : .aqua)!.performAsCurrentDrawingAppearance {
            NSColor.windowBackgroundColor.setFill()
            view.bounds.fill()
            view.draw(view.bounds)
        }
        let data = bitmap.representation(using: .png, properties: [:])!
        try data.write(to: URL(fileURLWithPath: ".build/\(name)-\(dark ? "dark" : "light").png"))
    }

    @MainActor
    static func main() async throws {
        _ = NSApplication.shared
        let strip = StatusStrip()
        let panel = ChartPanel()
        let stream = CandleStream()
        let prices = PriceStream()
        for market in Market.allCases {
            prices.start(market)
            for period in CandlePeriod.allCases {
                stream.start(market, period: period)
                precondition(stream.candles(for: .btc, quote: nil, now: Date()).isEmpty)
                for attempt in 1...65 {
                    try await Task.sleep(nanoseconds: 300_000_000)
                    let now = Date()
                    let rows = Coin.defaults.map { coin in
                        let quote = prices.book[coin]
                        let candles = stream.candles(for: coin, quote: quote, now: now)
                        return CoinDisplay(coin, quote: quote, bars: candles, now: now)
                    }
                    if rows.allSatisfy({ $0.time != nil && $0.bars.count == 30 }) {
                        for row in rows {
                            let plot = CandlePlot(row.bars)!
                            let rect = NSRect(x: 0, y: 0, width: 250, height: 65)
                            precondition(plot.y(plot.high, in: rect) >= plot.y(plot.low, in: rect))
                            precondition(zip(row.bars, row.bars.dropFirst()).allSatisfy {
                                $1.time.timeIntervalSince($0.time) == period.seconds
                            })
                        }
                        print("OK", market.name, period.name, "BTC + ETC, 30 bars each")
                        if period == .hour {
                            stream.start(market, period: period, coins: [.etc, .eth])
                            precondition(stream.candles(for: .btc, quote: nil, now: now).isEmpty)
                            precondition(stream.candles(for: .etc, quote: nil, now: now).count == 30)
                            precondition(stream.candles(for: .eth, quote: nil, now: now).isEmpty)
                        }
                        if market == .perp && period == .five {
                            let width = strip.update(rows)
                            strip.frame = NSRect(x: 0, y: 0, width: width, height: 22)
                            panel.update(rows, market: market, period: period)
                            for dark in [false, true] {
                                try save(strip, name: "strip", dark: dark)
                                try save(panel, name: "panel", dark: dark)
                            }
                        }
                        break
                    }
                    if attempt == 65 {
                        print("Missing data", market.name, period.name, rows.map { ($0.bars.count, $0.time != nil) })
                        exit(1)
                    }
                }
            }
        }
    }
}
