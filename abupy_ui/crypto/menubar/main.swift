import AppKit

@main
@MainActor
final class MenuApp: NSObject, NSApplicationDelegate, NSMenuDelegate {
    static func main() {
        let app = NSApplication.shared
        let delegate = MenuApp()
        app.setActivationPolicy(.accessory)
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }

    private let feed = PriceStream()
    private let history = CandleStream()
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let strip = StatusStrip()
    private let panel = ChartPanel()
    private let periodMenu = NSMenuItem()
    private let toggle = NSMenuItem()
    private var choices: [Market: NSMenuItem] = [:]
    private var periods: [CandlePeriod: NSMenuItem] = [:]
    private var market = Market(rawValue: UserDefaults.standard.string(forKey: "market") ?? "") ?? .perp
    private var period = CandlePeriod(rawValue: UserDefaults.standard.string(forKey: "period") ?? "") ?? .five
    private var showCharts = !UserDefaults.standard.bool(forKey: "pricesOnly")
    private var timer: Timer?
    private var checkText = CommandLine.arguments.contains("--check-display")
    private lazy var watchlist = Watchlist(market: market)
    private lazy var picker = WatchlistWindow { [weak self] list, focus in
        guard let self, list.market == self.market else { return }
        self.watchlist = list
        let index = focus.flatMap { list.coins.firstIndex(of: $0) } ?? 0
        self.page = index / self.pageSize
        self.reconnect()
    }
    private let manage = NSMenuItem()
    private let next = NSMenuItem()
    private let rotation = NSMenuItem()
    private let groupSize = NSMenuItem()
    private var pageSize = (1...3).contains(UserDefaults.standard.integer(forKey: "pageSize"))
        ? UserDefaults.standard.integer(forKey: "pageSize") : 3
    private var page = 0
    private var rotate = !UserDefaults.standard.bool(forKey: "pauseRotation")
    private var menuOpen = false
    private var nextRotation = Date.distantFuture
    private var pageCount: Int { watchlist.pageCount(size: pageSize) }
    private var visible: [Coin] { watchlist.page(page, size: pageSize) }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        menu.delegate = self
        let card = NSMenuItem()
        card.view = panel
        menu.addItem(card)
        menu.addItem(.separator())

        manage.target = self
        manage.action = #selector(showWatchlist)
        manage.image = NSImage(systemSymbolName: "magnifyingglass", accessibilityDescription: nil)
        manage.keyEquivalent = "f"
        menu.addItem(manage)
        next.target = self
        next.action = #selector(nextPage)
        menu.addItem(next)
        rotation.target = self
        rotation.title = "每 12 秒轮播自选"
        rotation.action = #selector(toggleRotation)
        menu.addItem(rotation)
        let sizes = NSMenu()
        for size in 1...3 {
            let option = sizes.addItem(withTitle: "每组最多 \(size) 个", action: #selector(selectPageSize(_:)), keyEquivalent: "")
            option.tag = size
            option.target = self
        }
        groupSize.submenu = sizes
        menu.addItem(groupSize)
        menu.addItem(.separator())
        let intervals = NSMenu()
        for interval in CandlePeriod.allCases {
            let option = intervals.addItem(withTitle: interval.name, action: #selector(selectPeriod(_:)), keyEquivalent: "")
            option.target = self
            periods[interval] = option
        }
        periodMenu.submenu = intervals
        menu.addItem(periodMenu)
        toggle.title = "菜单栏显示 K 线"
        toggle.target = self
        toggle.action = #selector(toggleCharts)
        menu.addItem(toggle)
        menu.addItem(.separator())
        for kind in Market.allCases {
            let choice = menu.addItem(withTitle: kind.name, action: #selector(selectMarket(_:)), keyEquivalent: "")
            choice.target = self
            choices[kind] = choice
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "重新连接", action: #selector(reconnect(_:)), keyEquivalent: "r").target = self
        menu.addItem(withTitle: "打开 ABU 交易台", action: #selector(openTerminal), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "退出 ABU 行情", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        if let button = item.button {
            button.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
            strip.autoresizingMask = [.width, .height]
            button.addSubview(strip)
        }
        item.menu = menu
        reconnect()
        let timer = Timer(timeInterval: 1, target: self, selector: #selector(render), userInfo: nil, repeats: true)
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(reconnect(_:)),
                                                            name: NSWorkspace.didWakeNotification, object: nil)
    }

    func menuWillOpen(_ menu: NSMenu) { menuOpen = true }

    func menuDidClose(_ menu: NSMenu) {
        menuOpen = false
        nextRotation = Date().addingTimeInterval(12)
    }

    @objc private func showWatchlist() { picker.show(watchlist) }

    @objc private func selectPageSize(_ sender: NSMenuItem) {
        guard (1...3).contains(sender.tag), pageSize != sender.tag else { return }
        let first = page * pageSize
        pageSize = sender.tag
        page = first / pageSize
        UserDefaults.standard.set(pageSize, forKey: "pageSize")
        reconnect()
    }

    @objc private func nextPage() {
        page = (page + 1) % pageCount
        reconnect()
    }

    @objc private func toggleRotation() {
        rotate.toggle()
        rotation.state = rotate ? .on : .off
        UserDefaults.standard.set(!rotate, forKey: "pauseRotation")
        nextRotation = Date().addingTimeInterval(12)
    }

    @objc private func selectMarket(_ sender: NSMenuItem) {
        guard let selected = choices.first(where: { $0.value === sender })?.key, selected != market else { return }
        market = selected
        watchlist = Watchlist(market: selected)
        page = 0
        if picker.window?.isVisible == true { picker.show(watchlist) }
        UserDefaults.standard.set(selected.rawValue, forKey: "market")
        reconnect()
    }

    @objc private func selectPeriod(_ sender: NSMenuItem) {
        guard let selected = periods.first(where: { $0.value === sender })?.key, selected != period else { return }
        period = selected
        UserDefaults.standard.set(selected.rawValue, forKey: "period")
        loadHistory()
    }

    @objc private func toggleCharts() {
        showCharts.toggle()
        UserDefaults.standard.set(!showCharts, forKey: "pricesOnly")
        render()
    }

    @objc private func reconnect(_ sender: Any? = nil) {
        for (kind, choice) in choices { choice.state = kind == market ? .on : .off }
        nextRotation = Date().addingTimeInterval(12)
        manage.title = "搜索与管理自选…  ·  \(watchlist.coins.count) 个"
        next.title = "下一组自选  ·  当前 \(page + 1) / \(pageCount)"
        next.isHidden = pageCount == 1
        rotation.isHidden = pageCount == 1
        rotation.state = rotate ? .on : .off
        groupSize.title = "每组最多显示  ·  \(pageSize) 个"
        for option in groupSize.submenu?.items ?? [] {
            option.state = option.tag == pageSize ? .on : .off
        }
        feed.start(market, coins: visible)
        loadHistory()
    }

    private func loadHistory() {
        periodMenu.title = "K 线周期  ·  " + period.name
        for (interval, choice) in periods { choice.state = interval == period ? .on : .off }
        history.start(market, period: period, coins: visible)
        render()
    }

    @objc private func openTerminal() {
        NSWorkspace.shared.open(URL(string: "http://127.0.0.1:8876/")!)
    }

    @objc private func render() {
        guard let button = item.button else { return }
        let now = Date()
        if rotate && pageCount > 1 && now >= nextRotation && !menuOpen && picker.window?.isVisible != true {
            nextPage()
            return
        }
        let book = feed.book
        let rows = visible.map { coin in
            CoinDisplay(coin, quote: book[coin],
                        bars: history.candles(for: coin, quote: book[coin], now: now), now: now)
        }
        let title = rows.map(\.statusLabel).joined(separator: "   ")
        panel.update(rows, market: market, period: period)
        toggle.state = showCharts ? .on : .off
        strip.isHidden = !showCharts
        if showCharts {
            if !button.title.isEmpty { button.title = "" }
            let width = strip.update(rows)
            if item.length != width { item.length = width }
            if strip.frame != button.bounds { strip.frame = button.bounds }
        } else {
            if item.length != NSStatusItem.variableLength { item.length = NSStatusItem.variableLength }
            if button.title != title { button.title = title }
            if checkText, rows.allSatisfy({ $0.time != nil }), let window = button.window {
                checkText = false
                let codes = rows.map { $0.coin.rawValue }.joined(separator: "/")
                let onScreen = window.screen?.frame.intersects(window.frame) == true
                let summary = "ABU Quotes · \(codes) · pricesOnly onScreen=\(onScreen) visible=\(window.isVisible)\n"
                FileHandle.standardError.write(Data(summary.utf8))
            }
        }
        let info = rows.map { $0.label + "   24h " + $0.percent }.joined(separator: "\n")
        let marketInfo = "OKX · " + market.name + " · " + period.name + " K 线"
        button.toolTip = marketInfo + "\n" + info
        button.setAccessibilityLabel(marketInfo + " " + info)
    }
}
