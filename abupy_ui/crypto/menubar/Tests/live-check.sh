#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
compile_check() {
    xcrun swiftc -swift-version 5 -module-cache-path .build/ModuleCache -parse-as-library Quotes.swift PriceStream.swift "$@"
}
compile_check Watchlist.swift Tests/Live.swift -o .build/check-live
compile_check Candles.swift Charts.swift Tests/Render.swift -o .build/check-charts
.build/check-live
.build/check-charts
