#!/usr/bin/env bash
# Build the native macOS SwiftUI widget (.app bundle) using Xcode Command Line Tools.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$ROOT/native-widget/AutoTraderWidget.app"
BIN="$APP/Contents/MacOS/AutoTraderWidget"

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key>
	<string>AutoTraderWidget</string>
	<key>CFBundleIdentifier</key>
	<string>com.autotrader.widget</string>
	<key>CFBundleName</key>
	<string>AutoTrader Widget</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>0.2.0</string>
	<key>CFBundleVersion</key>
	<string>2</string>
	<key>LSMinimumSystemVersion</key>
	<string>14.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSHighResolutionCapable</key>
	<true/>
</dict>
</plist>
PLIST

/usr/bin/swiftc -O -parse-as-library "$ROOT/native-widget/AutoTraderWidget.swift" -o "$BIN"
echo "Built $APP"
