import AppKit

// Exercise the AppKit views without reading the desktop, preferences or the network.
@main
struct LayoutTest {
    static func expect(_ value: Bool, _ message: String) {
        guard value else {
            print("FAIL · " + message)
            exit(1)
        }
    }

    @MainActor
    static func draw(_ view: NSView, name: String, dark: Bool) throws {
        let size = view.bounds.size
        let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2),
            pixelsHigh: Int(size.height * 2), bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
            isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        image.size = size
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: image)
        NSAppearance(named: dark ? .darkAqua : .aqua)!.performAsCurrentDrawingAppearance {
            NSColor.windowBackgroundColor.setFill()
            view.bounds.fill()
            view.draw(view.bounds)
        }
        if CommandLine.arguments.contains("--preview") {
            let suffix = dark ? "dark" : "light"
            let data = image.representation(using: .png, properties: [:])!
            try data.write(to: URL(fileURLWithPath: ".build/layout-\(name)-\(suffix).png"))
        }
    }

    @MainActor
    static func main() throws {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        func row(_ coin: Coin, price: Double) -> CoinDisplay {
            let quote = Quote(last: price, open: price * 0.95, milliseconds: 1_800_000_000_000, local: false)
            let bar = Candle(time: now, open: price * 0.98, high: price * 1.1, low: price * 0.9,
                             close: price, closed: false)
            return CoinDisplay(coin, quote: quote, bars: Array(repeating: bar, count: 30), now: now)
        }
        let first = row(.btc, price: 65432.1)
        let strip = StatusStrip()
        let single = strip.update([first])
        let pair = strip.update([first, first])
        let three = strip.update([first, first, first])
        expect(pair > single && three - pair == pair - single, "状态栏间隔不得随数量变化")
        let panel = ChartPanel()
        panel.update([first], market: .spot, period: .hour)
        let oneHeight = panel.frame.height
        panel.update([first, first], market: .perp, period: .one)
        let twoHeight = panel.frame.height
        panel.update([first, first, first], market: .spot, period: .hour)
        let threeHeight = panel.frame.height
        expect(twoHeight > oneHeight && threeHeight - twoHeight == twoHeight - oneHeight,
               "卡片高度应按行情条数调整")
        panel.update([first], market: .perp, period: .five)
        expect(panel.frame.height == oneHeight, "取消自选后卡片应回缩")
        let long = Coin(rawValue: "WWWWWWWWWWWWWWWW")!
        let rows = [first, row(long, price: 0.00000012345), CoinDisplay(.eth, quote: nil, bars: [], now: now)]
        expect(first.statusLabel == first.label, "常规代码完整显示")
        expect(rows[1].label.contains(long.rawValue) && rows[1].statusLabel.contains("…")
               && rows[1].statusLabel.hasSuffix(rows[1].price), "长代码只能缩写状态栏名称，价格必须完整")
        expect(strip.width(for: []) == 0, "空行情不应占用宽度")
        for n in 1...rows.count {
            let current = Array(rows.prefix(n))
            let width = strip.width(for: current)
            expect(width == strip.update(current), "状态栏预估和实际宽度应一致")
            strip.setFrameSize(NSSize(width: width, height: 22))
            panel.update(current, market: .spot, period: .hour)
            expect(panel.bounds.height == oneHeight + CGFloat(n - 1) * (twoHeight - oneHeight),
                   "缺失报价也应保留该币种的空间")
            for dark in [false, true] {
                try draw(panel, name: "panel", dark: dark)
                try draw(strip, name: "strip", dark: dark)
            }
        }
        print("OK · 菜单栏宽度、卡片高度及明暗绘图")
    }
}
