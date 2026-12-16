import AppKit

// Native AppKit views use an upward Y axis, so highs are always above lows.
struct CandlePlot {
    let bars: [Candle]
    let low: Double
    let high: Double

    init?(_ bars: [Candle]) {
        guard let low = bars.map(\.low).min(), let high = bars.map(\.high).max() else { return nil }
        self.bars = bars
        self.low = low
        self.high = high
    }

    func y(_ price: Double, in rect: NSRect) -> CGFloat {
        guard high > low else { return rect.midY }
        return rect.minY + rect.height * CGFloat((price - low) / (high - low))
    }

    static func color(up: Bool) -> NSColor {
        let dark = NSAppearance.currentDrawing().bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        if up {
            return dark ? NSColor(srgbRed: 0.21, green: 0.85, blue: 0.65, alpha: 1)
                        : NSColor(srgbRed: 0.01, green: 0.53, blue: 0.40, alpha: 1)
        }
        return dark ? NSColor(srgbRed: 1, green: 0.43, blue: 0.49, alpha: 1)
                    : NSColor(srgbRed: 0.84, green: 0.20, blue: 0.29, alpha: 1)
    }

    func draw(in rect: NSRect) {
        let step = rect.width / CGFloat(bars.count)
        let width = max(2, floor(step * 0.68))
        for (index, bar) in bars.enumerated() {
            let center = rect.minX + (CGFloat(index) + 0.5) * step
            let opening = y(bar.open, in: rect)
            let closing = y(bar.close, in: rect)
            let bottom = y(bar.low, in: rect)
            let height = max(1, abs(closing - opening))
            Self.color(up: bar.close >= bar.open).setFill()
            NSRect(x: floor(center), y: bottom, width: 1, height: max(1, y(bar.high, in: rect) - bottom)).fill()
            NSRect(x: floor(center - width / 2), y: (opening + closing - height) / 2,
                   width: width, height: height).fill()
        }
    }
}

struct CoinDisplay: Equatable {
    let coin: Coin
    let price: String
    let change: Double?
    let time: Date?
    let bars: [Candle]

    init(_ coin: Coin, quote: Quote?, bars: [Candle], now: Date) {
        self.coin = coin
        self.bars = bars
        let current = quote.flatMap { $0.fresh(now) ? $0 : nil }
        price = current.map { coin.price($0.last) } ?? "—"
        change = current.flatMap { tick in tick.open.map { 100 * (tick.last / $0 - 1) } }
        time = current?.time
    }

    var label: String { coin.rawValue + " " + price }
    var statusLabel: String {
        let code = coin.rawValue
        guard code.count > 10 else { return label }
        return "\(code.prefix(5))…\(code.suffix(3)) \(price)"
    }
    var percent: String { change.map { String(format: "%+.2f%%", $0) } ?? "—" }
}

private func measured(_ value: String, _ font: NSFont) -> CGFloat {
    ceil(value.size(withAttributes: [.font: font]).width)
}

private func text(_ value: String, x: CGFloat, y: CGFloat, font: NSFont,
                  color: NSColor = .labelColor, trailing: Bool = false, maxWidth: CGFloat = .infinity) {
    var attrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: color]
    var size = value.size(withAttributes: attrs)
    if size.width > maxWidth && maxWidth > 0 {
        attrs[.font] = NSFont(descriptor: font.fontDescriptor, size: floor(font.pointSize * maxWidth / size.width))
        size = value.size(withAttributes: attrs)
    }
    value.draw(at: NSPoint(x: round(trailing ? x - size.width : x), y: round(y - size.height / 2)),
               withAttributes: attrs)
}

// Keep mouse and keyboard handling on the native status button, including menu tracking.
final class StatusStrip: NSView {
    private let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
    private var rows: [CoinDisplay] = []
    private let chartWidth: CGFloat = 36
    private let chartGap: CGFloat = 4
    private let gap: CGFloat = 9
    private let inset: CGFloat = 5
    private var checkDisplay = CommandLine.arguments.contains("--check-display")

    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    func width(for rows: [CoinDisplay]) -> CGFloat {
        guard !rows.isEmpty else { return 0 }
        let margins = 2 * inset + CGFloat(rows.count - 1) * gap
        return rows.reduce(margins) { $0 + measured($1.statusLabel, font) + chartGap + chartWidth }
    }

    func update(_ rows: [CoinDisplay]) -> CGFloat {
        if self.rows != rows {
            self.rows = rows
            needsDisplay = true
        }
        return width(for: rows)
    }

    override func draw(_ dirtyRect: NSRect) {
        var x = inset
        for row in rows {
            text(row.statusLabel, x: x, y: bounds.midY, font: font)
            x += measured(row.statusLabel, font) + chartGap
            if row.time != nil, let plot = CandlePlot(Array(row.bars.suffix(9))) {
                plot.draw(in: NSRect(x: x, y: floor(bounds.midY) - 8, width: chartWidth, height: 16))
            } else {
                NSColor.tertiaryLabelColor.setFill()
                NSRect(x: x + 3, y: bounds.midY, width: chartWidth - 6, height: 1).fill()
            }
            x += chartWidth + gap
        }
        // Smoke check the actual menu bar window without screen recording or accessibility access.
        if checkDisplay, let window, !rows.isEmpty,
           rows.allSatisfy({ $0.time != nil && $0.bars.count >= 9 }) {
            checkDisplay = false
            let fits = x - gap + inset <= bounds.width && bounds.height >= 16
            let onScreen = window.screen?.frame.intersects(window.frame) == true
            let symbols = rows.map { $0.coin.rawValue }.joined(separator: "/")
            let status = "ABU Quotes · \(symbols) · bars=\(rows.map { $0.bars.count })" +
                " fits=\(fits) onScreen=\(onScreen) visible=\(window.isVisible)\n"
            FileHandle.standardError.write(Data(status.utf8))
        }
    }
}

final class ChartPanel: NSView {
    private var rows: [CoinDisplay] = []
    private var market: Market = .perp
    private var period: CandlePeriod = .five
    private let small = NSFont.monospacedDigitSystemFont(ofSize: 10, weight: .regular)
    private let label = NSFont.systemFont(ofSize: 12, weight: .medium)
    private let price = NSFont.monospacedDigitSystemFont(ofSize: 15, weight: .semibold)
    private let clock = DateFormatter()
    private let headerHeight: CGFloat = 40
    private let rowHeight: CGFloat = 134

    init() {
        super.init(frame: NSRect(x: 0, y: 0, width: 356, height: headerHeight))
        setAccessibilityElement(true)
        setAccessibilityRole(.group)
    }

    required init?(coder: NSCoder) { nil }

    func update(_ rows: [CoinDisplay], market: Market, period: CandlePeriod) {
        guard self.rows != rows || self.market != market || self.period != period else { return }
        if self.rows.count != rows.count {
            setFrameSize(NSSize(width: frame.width, height: headerHeight + rowHeight * CGFloat(rows.count)))
        }
        self.rows = rows
        self.market = market
        self.period = period
        let summary = rows.map { $0.label + "，24 小时 " + $0.percent }.joined(separator: "。")
        setAccessibilityLabel("OKX " + market.name + "，" + period.name + " K 线。" + summary)
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        let right = bounds.maxX - 16
        let headingY = bounds.maxY - 18
        text("OKX  ·  " + market.name, x: 16, y: headingY, font: label, color: .secondaryLabelColor)
        text(period.name + " K 线", x: right, y: headingY, font: label, color: .secondaryLabelColor, trailing: true)
        for (index, row) in rows.enumerated() {
            let top = bounds.maxY - headerHeight - 12 - rowHeight * CGFloat(index)
            if index > 0 {
                NSColor.separatorColor.setFill()
                NSRect(x: 16, y: top + 15, width: right - 16, height: 0.5).fill()
            }
            let change = "24h  " + row.percent
            let changeWidth = min(114, measured(change, label))
            let color = row.change.map { CandlePlot.color(up: $0 >= 0) } ?? .secondaryLabelColor
            let available = right - 16 - changeWidth - 10
            let heading = row.coin.rawValue + "  " + row.price
            let title = measured(heading, price) > available * 1.25 ? row.statusLabel : heading
            text(title, x: 16, y: top, font: price, maxWidth: available)
            text(change, x: right, y: top, font: label, color: color, trailing: true, maxWidth: changeWidth)
            guard let plot = CandlePlot(row.bars), let start = row.bars.first, let last = row.bars.last else {
                text("等待 K 线数据…", x: 16, y: top - 58, font: label, color: .secondaryLabelColor)
                continue
            }
            let high = row.coin.price(plot.high)
            let low = row.coin.price(plot.low)
            let scaleWidth = min(110, max(56, measured(high, small), measured(low, small)))
            let box = NSRect(x: 16, y: top - 86, width: right - 16 - scaleWidth - 10, height: 65)
            NSColor.separatorColor.withAlphaComponent(0.25).setFill()
            for y in [box.minY, box.midY, box.maxY] {
                NSRect(x: box.minX, y: y, width: box.width, height: 0.5).fill()
            }
            plot.draw(in: box)
            text(high, x: right, y: box.maxY, font: small, color: .secondaryLabelColor,
                 trailing: true, maxWidth: scaleWidth)
            text(low, x: right, y: box.minY, font: small, color: .secondaryLabelColor,
                 trailing: true, maxWidth: scaleWidth)
            clock.dateFormat = period == .hour ? "MM/dd HH:mm" : "HH:mm"
            let span = clock.string(from: start.time) + " – " + clock.string(from: last.time)
            text(span, x: 16, y: top - 104, font: small, color: .secondaryLabelColor)
            clock.dateFormat = "HH:mm:ss"
            let freshness = row.time.map { clock.string(from: $0) } ?? "报价过期"
            let state = last.closed ? "已收盘" : "形成中"
            text(state + "   " + freshness, x: right, y: top - 104, font: small, color: .secondaryLabelColor, trailing: true)
        }
    }
}
