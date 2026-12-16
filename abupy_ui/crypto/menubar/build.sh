#!/bin/sh
set -eu
cd "$(dirname "$0")"
app=".build/ABU Quotes.app"
mkdir -p "$app/Contents/MacOS"
build_swift() {
    xcrun swiftc -swift-version 5 -target "$(uname -m)-apple-macosx12.0" -module-cache-path .build/ModuleCache "$@"
}
build_swift Quotes.swift Candles.swift Tests/CandlesTest.swift Tests/main.swift -o .build/tests
.build/tests
build_swift -parse-as-library Quotes.swift Watchlist.swift Tests/WatchlistTest.swift -o .build/check-list
.build/check-list
build_swift -parse-as-library Quotes.swift Watchlist.swift WatchlistWindow.swift Tests/PickerTest.swift -o .build/check-picker
.build/check-picker
build_swift -parse-as-library Quotes.swift Candles.swift Charts.swift Tests/Layout.swift -o .build/layout-tests
.build/layout-tests
build_swift -O -parse-as-library Quotes.swift PriceStream.swift Candles.swift Charts.swift Watchlist.swift WatchlistWindow.swift main.swift -o "$app/Contents/MacOS/ABUQuotes"
plutil -lint Info.plist
cp Info.plist "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
printf 'Built %s/%s\n' "$PWD" "$app"
