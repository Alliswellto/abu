import Foundation

@MainActor
final class PriceStream {
    private let localURL: URL
    private let local: URLSession
    private let remote: URLSession
    private var stream: Task<Void, Never>?
    private var backup: Task<Void, Never>?
    private var activeMarket: Market?
    private(set) var book = QuoteBook()

    init(localURL: URL = Feed.localURL) {
        self.localURL = localURL
        let loopback = URLSessionConfiguration.ephemeral
        loopback.connectionProxyDictionary = [:]
        loopback.timeoutIntervalForRequest = 20
        local = URLSession(configuration: loopback)
        let config = URLSessionConfiguration.ephemeral
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 5
        remote = URLSession(configuration: config)
    }

    func start(_ market: Market, coins: [Coin] = Coin.defaults) {
        stream?.cancel()
        backup?.cancel()
        if activeMarket == market {
            book.retain(coins)
        } else {
            book = QuoteBook()
        }
        activeMarket = market
        guard !coins.isEmpty else { return }
        stream = Task { [weak self, local, localURL] in
            while !Task.isCancelled {
                do {
                    var request = URLRequest(url: localURL)
                    request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    let (bytes, response) = try await local.bytes(for: request)
                    guard (response as? HTTPURLResponse)?.statusCode == 200,
                          response.mimeType == "text/event-stream" else { throw URLError(.badServerResponse) }
                    for try await line in bytes.lines {
                        try Task.checkCancellation()
                        self?.book.merge(Feed.snapshot(line, market: market, coins: coins), now: Date())
                    }
                } catch {
                    if Task.isCancelled { return }
                }
                try? await Task.sleep(nanoseconds: 20_000_000_000)
            }
        }
        backup = Task { [weak self, remote] in
            // A newly selected symbol might have no local SSE source.
            try? await Task.sleep(nanoseconds: 300_000_000)
            while !Task.isCancelled {
                let now = Date()
                let missing = coins.filter { coin in
                    guard let tick = self?.book[coin], tick.local else { return true }
                    return !tick.fresh(now) || now.timeIntervalSince(tick.time) > 7
                }
                await withTaskGroup(of: (Coin, Quote?).self) { group in
                    for coin in missing {
                        group.addTask { [remote] in
                            guard let (data, response) = try? await remote.data(from: Feed.tickerURL(coin, market: market)),
                                  (response as? HTTPURLResponse)?.statusCode == 200 else { return (coin, nil) }
                            return (coin, Feed.ticker(data, coin: coin, market: market))
                        }
                    }
                    for await (coin, value) in group {
                        if !Task.isCancelled, let value { self?.book.merge([coin: value], now: Date()) }
                    }
                }
                try? await Task.sleep(nanoseconds: 5_000_000_000)
            }
        }
    }

    deinit {
        stream?.cancel()
        backup?.cancel()
    }
}
