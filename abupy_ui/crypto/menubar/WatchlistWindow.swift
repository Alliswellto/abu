import AppKit

@MainActor
final class WatchlistWindow: NSWindowController, NSTableViewDataSource, NSTableViewDelegate, NSSearchFieldDelegate {
    private let search = NSSearchField()
    private let scope = NSSegmentedControl(labels: ["全部", "已选"], trackingMode: .selectOne, target: nil, action: nil)
    private let heading = NSTextField(labelWithString: "")
    private let info = NSTextField(labelWithString: "")
    private let empty = NSTextField(labelWithString: "")
    private let table = NSTableView()
    private let changed: (Watchlist, Coin?) -> Void
    private var list = Watchlist(market: .perp)
    private var catalog: [Coin] = []
    private var rows: [Coin] = []
    private var refresh: Task<Void, Never>?

    init(changed: @escaping (Watchlist, Coin?) -> Void) {
        self.changed = changed
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 514, height: 512),
                              styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        super.init(window: window)
        window.isReleasedWhenClosed = false
        window.title = "ABU 行情 · 菜单栏自选"
        window.center()
        let content = window.contentView!
        heading.font = .systemFont(ofSize: 16, weight: .semibold)
        heading.frame = NSRect(x: 20, y: 466, width: 266, height: 24)
        content.addSubview(heading)
        scope.frame = NSRect(x: 301, y: 464, width: 195, height: 30)
        scope.setWidth(83, forSegment: 0)
        scope.setWidth(99, forSegment: 1)
        scope.target = self
        scope.action = #selector(filterChanged)
        content.addSubview(scope)
        search.frame = NSRect(x: 20, y: 425, width: 474, height: 28)
        search.controlSize = .large
        search.placeholderString = "搜索代码、交易对或常用中文名，如 ETH、SOL/USDT、以太经典"
        search.setAccessibilityLabel("搜索自选行情")
        search.delegate = self
        content.addSubview(search)

        let scroll = NSScrollView(frame: NSRect(x: 20, y: 88, width: 474, height: 325))
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .bezelBorder
        table.headerView = nil
        table.rowHeight = 38
        table.intercellSpacing = NSSize(width: 0, height: 1)
        table.usesAlternatingRowBackgroundColors = true
        table.selectionHighlightStyle = .none
        table.style = .plain
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("instrument"))
        column.width = scroll.contentSize.width
        column.resizingMask = .autoresizingMask
        table.addTableColumn(column)
        table.columnAutoresizingStyle = .lastColumnOnlyAutoresizingStyle
        table.dataSource = self
        table.delegate = self
        scroll.documentView = table
        content.addSubview(scroll)
        empty.frame = NSRect(x: 30, y: 242, width: 454, height: 20)
        empty.textColor = .secondaryLabelColor
        empty.alignment = .center
        content.addSubview(empty)
        info.frame = NSRect(x: 20, y: 58, width: 474, height: 19)
        info.font = .systemFont(ofSize: 12)
        info.textColor = .secondaryLabelColor
        content.addSubview(info)
        let reset = NSButton(title: "恢复 BTC 和 ETC", target: self, action: #selector(resetSelection))
        reset.frame = NSRect(x: 13, y: 12, width: 146, height: 32)
        content.addSubview(reset)
        let done = NSButton(title: "完成", target: self, action: #selector(close))
        done.frame = NSRect(x: 404, y: 12, width: 96, height: 32)
        done.keyEquivalent = "\u{1b}"
        content.addSubview(done)
    }

    required init?(coder: NSCoder) { nil }

    func show(_ list: Watchlist) {
        configure(list, catalog: Catalog.saved(list.market))
        showWindow(nil)
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        window?.makeFirstResponder(search)
        info.stringValue = "正在更新 OKX 交易对列表…    勾选即时生效，仅用于行情展示。"
        refresh = Task { [weak self] in
            let result = try? await Catalog.load(list.market)
            guard !Task.isCancelled, let self else { return }
            if let result {
                Catalog.save(result, market: list.market)
                self.catalog = result
                self.filterChanged()
                self.info.stringValue = "勾选即时生效，至少保留一项。现货与永续分开保存，仅用于行情展示。"
            } else {
                self.info.stringValue = "交易对列表更新失败，暂用本机列表。请联网后重新打开自选。"
            }
        }
    }

    func configure(_ list: Watchlist, catalog: [Coin]) {
        refresh?.cancel()
        self.list = list
        self.catalog = catalog
        heading.stringValue = "OKX  ·  " + list.market.name
        scope.selectedSegment = 0
        search.stringValue = ""
        filterChanged()
    }

    func controlTextDidChange(_ notification: Notification) { filterChanged() }

    @objc private func filterChanged() {
        reload()
        if !rows.isEmpty { table.scrollRowToVisible(0) }
    }

    private func reload() {
        scope.setLabel("全部 \(catalog.count)", forSegment: 0)
        scope.setLabel("已选 \(list.coins.count)", forSegment: 1)
        rows = list.matches(search.stringValue, in: scope.selectedSegment == 1 ? [] : catalog)
        empty.stringValue = scope.selectedSegment == 1 ? "已选中没有匹配项，切换到「全部」搜索" : "当前市场没有匹配项，试试其他代码或切换市场"
        empty.isHidden = !rows.isEmpty
        table.reloadData()
    }

    @objc private func resetSelection() {
        list.reset()
        search.stringValue = ""
        filterChanged()
        changed(list, nil)
    }

    @objc private func choose(_ sender: NSButton) {
        guard rows.indices.contains(sender.tag) else { return }
        let coin = rows[sender.tag]
        guard list.toggle(coin) else { sender.state = .on; return }
        reload()
        changed(list, list.coins.contains(coin) ? coin : nil)
    }

    @objc private func pin(_ sender: NSButton) {
        guard rows.indices.contains(sender.tag) else { return }
        let coin = rows[sender.tag]
        list.moveFirst(coin)
        filterChanged()
        changed(list, coin)
    }

    func numberOfRows(in tableView: NSTableView) -> Int { rows.count }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let coin = rows[row]
        let selected = list.coins.contains(coin)
        let cell = NSTableCellView(frame: NSRect(x: 0, y: 0, width: tableColumn?.width ?? 450, height: 38))
        let check = NSButton(checkboxWithTitle: coin.rawValue, target: self, action: #selector(choose(_:)))
        check.font = .systemFont(ofSize: 13, weight: .semibold)
        check.state = selected ? .on : .off
        check.isEnabled = !selected || list.coins.count > 1
        check.tag = row
        check.frame = NSRect(x: 10, y: 8, width: 154, height: 22)
        check.toolTip = list.market.instrument(coin)
        cell.addSubview(check)
        let pair = list.market.instrument(coin)
        let label = NSTextField(labelWithString: coin.displayName.isEmpty ? pair : coin.displayName + "  ·  " + pair)
        label.frame = NSRect(x: 166, y: 9, width: 217, height: 19)
        label.lineBreakMode = .byTruncatingTail
        label.toolTip = label.stringValue
        label.font = .systemFont(ofSize: 12)
        label.textColor = .secondaryLabelColor
        cell.addSubview(label)
        if selected && list.coins.first != coin {
            let top = NSButton(title: "置顶", target: self, action: #selector(pin(_:)))
            top.controlSize = .small
            top.tag = row
            top.frame = NSRect(x: cell.frame.width-66, y: 6, width: 58, height: 26)
            top.autoresizingMask = [.minXMargin]
            top.setAccessibilityLabel("置顶 " + coin.rawValue)
            cell.addSubview(top)
        }
        return cell
    }
}
