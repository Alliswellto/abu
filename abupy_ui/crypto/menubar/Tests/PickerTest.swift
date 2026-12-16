import AppKit

// Only exercises this app's views. No HTTP or access to the user's saved watchlist.
@main
struct PickerTest {
    @MainActor
    static func main() throws {
        _ = NSApplication.shared
        let suite = "local.abupy.picker." + UUID().uuidString
        let store = UserDefaults(suiteName: suite)!
        defer { store.removePersistentDomain(forName: suite) }
        var result = Watchlist(market: .perp, store: store)
        let picker = WatchlistWindow { list, _ in result = list }
        picker.configure(result, catalog: [.btc,.eth,.etc,Coin(rawValue: "SOL")!])
        let view = picker.window!.contentView!
        view.layoutSubtreeIfNeeded()
        func descendants(_ item: NSView) -> [NSView] {
            return [item] + item.subviews.flatMap { descendants($0) }
        }
        let search = descendants(view).compactMap { $0 as? NSSearchField }.first!
        let table = descendants(view).compactMap { $0 as? NSTableView }.first!
        precondition(table.numberOfRows == 4)
        func query(_ q: String) {
            search.stringValue = q
            picker.controlTextDidChange(Notification(name: NSControl.textDidChangeNotification, object: search))
            view.layoutSubtreeIfNeeded()
        }
        func rowButton(_ title: String) -> NSButton {
            let cell = table.view(atColumn: 0, row: 0, makeIfNecessary: true)!
            return descendants(cell).compactMap { $0 as? NSButton }.first { $0.title == title }!
        }
        query("eth/usdt")
        precondition(table.numberOfRows == 1)
        rowButton("ETH").performClick(nil)
        precondition(result.coins == [.btc,.etc,.eth])
        rowButton("置顶").performClick(nil)
        precondition(result.coins == [.eth,.btc,.etc])
        query("none1111")
        precondition(table.numberOfRows == 0)
        query("以太经典")
        rowButton("ETC").performClick(nil)
        precondition(result.coins == [.eth,.btc])
        query("")
        if CommandLine.arguments.contains("--preview") {
            view.wantsLayer = true
            view.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
            picker.window!.setFrameOrigin(NSPoint(x: -20000, y: -20000))
            picker.window!.orderFront(nil)
            view.display()
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.15))
            let image = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
            view.cacheDisplay(in: view.bounds, to: image)
            try image.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: ".build/picker.png"))
        }
        print("OK · 自选窗口、搜索、勾选、置顶和移除")
    }
}
