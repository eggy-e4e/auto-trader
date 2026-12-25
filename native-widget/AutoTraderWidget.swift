import SwiftUI
import AppKit

let projectRoot: String = resolveProjectRoot()

func resolveProjectRoot() -> String {
    let fm = FileManager.default
    func isValidRoot(_ p: String) -> Bool {
        fm.fileExists(atPath: (p as NSString).appendingPathComponent("pyproject.toml")) ||
            fm.fileExists(atPath: (p as NSString).appendingPathComponent("src/autotrader"))
    }
    let env = ProcessInfo.processInfo.environment
    for candidate in [env["AUTOTRADER_HOME"], UserDefaults.standard.string(forKey: "autotrader_project_root")] {
        if let p = candidate, isValidRoot(p) { return p }
    }
    var dir = URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
    if let exe = Bundle.main.executableURL { dir = exe.deletingLastPathComponent() }
    for _ in 0..<8 {
        let p = dir.path
        if isValidRoot(p) { return p }
        let parent = dir.deletingLastPathComponent()
        if parent.path == dir.path { break }
        dir = parent
    }
    let cwd = fm.currentDirectoryPath
    if isValidRoot(cwd) { return cwd }
    return NSHomeDirectory()
}

// MARK: - Palette & Themes

enum Palette {
    static let accent = Color(red: 1.0, green: 0.30, blue: 0.28)
    static let live = Color(red: 0.24, green: 0.86, blue: 0.55)
    static let danger = Color(red: 1.0, green: 0.28, blue: 0.28)
    static let warn = Color(red: 1.0, green: 0.72, blue: 0.24)
    static let bidding = Color(red: 0.50, green: 0.72, blue: 1.0)
    static let textPrimary = Color(white: 0.97)
    static let textSecondary = Color(white: 0.80)
    static let textTertiary = Color(white: 0.64)
    static let hairline = Color.white.opacity(0.12)
    static let cardFill = Color.white.opacity(0.06)
}

enum WidgetMode: String {
    case polymarket
    case hyperliquid
}

struct ThemeSpec {
    let accent: Color
    let accentBright: Color
    let accentDeep: Color
    let bgTop: Color
    let bgBottom: Color
    let glowBottom: Color
    let btnOnTop: Color
    let btnOnBottom: Color
    let btnOffTop: Color
    let btnOffBottom: Color

    var gradient: LinearGradient {
        LinearGradient(colors: [accentDeep, accentBright], startPoint: .topLeading, endPoint: .bottomTrailing)
    }

    static let pm = ThemeSpec(
        accent: Color(red: 1.0, green: 0.31, blue: 0.28),
        accentBright: Color(red: 1.0, green: 0.56, blue: 0.42),
        accentDeep: Color(red: 0.78, green: 0.10, blue: 0.18),
        bgTop: Color(red: 0.21, green: 0.035, blue: 0.06),
        bgBottom: Color(red: 0.055, green: 0.015, blue: 0.028),
        glowBottom: Color(red: 0.60, green: 0.06, blue: 0.11).opacity(0.30),
        btnOnTop: Color(red: 1.0, green: 0.40, blue: 0.35),
        btnOnBottom: Color(red: 0.84, green: 0.12, blue: 0.20),
        btnOffTop: Color(red: 0.60, green: 0.11, blue: 0.16),
        btnOffBottom: Color(red: 0.37, green: 0.05, blue: 0.09)
    )

    static let hl = ThemeSpec(
        accent: Color(red: 0.44, green: 0.99, blue: 0.73),
        accentBright: Color(red: 0.18, green: 0.88, blue: 0.58),
        accentDeep: Color(red: 0.03, green: 0.52, blue: 0.31),
        bgTop: Color(red: 0.025, green: 0.18, blue: 0.115),
        bgBottom: Color(red: 0.006, green: 0.042, blue: 0.028),
        glowBottom: Color(red: 0.02, green: 0.50, blue: 0.27).opacity(0.24),
        btnOnTop: Color(red: 0.52, green: 0.99, blue: 0.75),
        btnOnBottom: Color(red: 0.14, green: 0.80, blue: 0.52),
        btnOffTop: Color(red: 0.72, green: 0.18, blue: 0.18),
        btnOffBottom: Color(red: 0.42, green: 0.06, blue: 0.09)
    )
}

// MARK: - Models

struct OrderBudget: Codable {
    let day_used: Int
    let day_cap: Int
    let week_used: Int
    let week_cap: Int
}

struct AutomationInfo: Codable {
    let loaded: Bool
    let running: Bool
    let pid: Int?
}

struct PortCache: Codable {
    let equity: Double?
    let cash_usd: Double?
    let positions_value: Double?
    let open_exposure_total: Double?
    let active_positions: Int?
    let live_open_orders: Int?
    let updated_at: String?
}

struct TotalsInfo: Codable {
    let settled_count: Int
    let realized_pnl: Double
    let wins: Int
    let avg_clv: Double?
}

struct BetRow: Codable, Identifiable {
    var id: String { order_id ?? ((question ?? "") + (placed_at ?? "") + (status ?? "")) }
    let order_id: String?
    let question: String?
    let outcome: String?
    let league: String?
    let price: Double?
    let shares: Double?
    let size_matched: Double?
    let stake: Double?
    let status: String?
    let pnl: Double?
    let clv: Double?
    let placed_at: String?
    let best_bid: Double?
    let best_ask: Double?
    let spread: Double?
    let model_prob: Double?
    let sold_shares: Double?
    let sale_proceeds: Double?
    let note: String?
}

struct StatusSnapshot: Codable {
    let updated_at: String?
    let wallet: String?
    let stopped: Bool
    let halted: Bool
    let halt_reason: String?
    let automation: AutomationInfo
    let port: PortCache
    let order_budget: OrderBudget
    let totals: TotalsInfo
    let open_bets: [BetRow]
    let recent_orders: [BetRow]
}

// MARK: - Hyperliquid Models

struct HlPort: Codable {
    let equity: Double
    let sleeve_equity: Double?
    let mock_equity: Double?
    let mock_free_usdc: Double?
    let virtual_capital: Double
    let peak_equity: Double
    let drawdown_usd: Double
    let realized_pnl: Double
    let unrealized_pnl: Double
    let daily_realized_pnl: Double
    let daily_loss_limit_usd: Double
    let max_drawdown_usd: Double
    let testnet_usdc: Double?
    let margin_used: Double
    let open_risk_usd: Double
    let open_count: Int
    let max_open_positions: Int
}

struct HlLimits: Codable {
    let leverage: Double
    let max_leverage: Double
    let max_margin_per_position_usd: Double
    let risk_per_trade_usd: Double
    let cluster_max_positions: Int
    let cluster_open: [String: Int]
}

struct HlTotals: Codable {
    let closed_count: Int
    let wins: Int
    let realized_pnl: Double
}

struct HlPosition: Codable, Identifiable {
    var id: String { coin }
    let coin: String
    let side: String
    let size: Double
    let entry_price: Double
    let mark_price: Double
    let notional: Double
    let leverage: Double
    let margin_used: Double
    let upnl: Double
    let roe_pct: Double
    let liq_px: Double?
    let liq_dist_pct: Double?
    let sl_price: Double?
    let tp_price: Double?
    let sl_dist_pct: Double?
    let tp_dist_pct: Double?
    let risk_usd: Double
    let cluster: String
    let age_min: Double?
    let protected: Bool
    let sl_pct: Double?
    let tp_pct: Double?
    let liq_pct: Double?
    let strategy: String?
    let tp_locked: Bool?
    let pyramid: Bool?
    let tranches: Int?
    let max_tranches: Int?
}

struct HlShadowPos: Codable, Identifiable {
    let id: Int
    let coin: String?
    let kind: String?
    let side: String?
    let size: Double?
    let entry_price: Double?
    let mark_price: Double?
    let sl_price: Double?
    let tp_price: Double?
    let leverage: Double?
    let upnl: Double?
    let funding: Double?
    let strategy: String?
    let age_min: Double?
    let apr_pct: Double?
    let hl_leg: String?
    let bn_leg: String?
}

struct HlShadowSleeve: Codable, Identifiable {
    let id: String
    let label: String?
    let style: String?
    let realized_pnl: Double?
    let upnl: Double?
    let open_count: Int?
    let pending_count: Int?
    let closed_count: Int?
    let wins: Int?
    let best_spread_apr: Double?
    let min_apr_pct: Double?
    let positions: [HlShadowPos]?
}

struct HlShadowSnapshot: Codable {
    let note: String?
    let realized_pnl: Double?
    let upnl_total: Double?
    let open_count: Int?
    let pending_count: Int?
    let closed_count: Int?
    let sleeves: [HlShadowSleeve]?
}

struct HlWatch: Codable, Identifiable {
    var id: String { coin }
    let coin: String
    let price: Double
    let chg_pct: Double?
    let ema_fast: Int
    let ema_slow: Int
    let ema_gap_bps: Double?
    let trend: String
    let max_lev: Int
    let cluster: String
    let state: String
    let cooldown_sec: Int
    let spark: [Double]
    let strategy: String?
    let mandate_desc: String?
    let entry_mode: String?
    let mandate_lev: Double?
}

struct HlClosed: Codable, Identifiable {
    let id: Int
    let coin: String
    let side: String
    let size: Double
    let entry_price: Double
    let exit_price: Double?
    let pnl: Double
    let leverage: Double
    let close_reason: String
    let time: String
}

struct HlFeedItem: Codable, Identifiable {
    let id: Int
    let time: String
    let coin: String
    let label: String
    let tone: String
    let text: String
}

struct HlSnapshot: Codable {
    let updated_at: String
    let network: String
    let wallet: String
    let stopped: Bool
    let halted: Bool
    let halt_reason: String
    let automation: AutomationInfo
    let port: HlPort
    let limits: HlLimits
    let totals: HlTotals
    let positions: [HlPosition]
    let watch: [HlWatch]
    let closed: [HlClosed]
    let feed: [HlFeedItem]
    let error_note: String?
    let action_warning: String?
    let shadow: HlShadowSnapshot?
}

// MARK: - Backend runner

private let backendSerialLock = NSLock()

func runBackend<T: Decodable>(args: [String], timeout: TimeInterval = 30, as type: T.Type) async -> T? {
    await withCheckedContinuation { cont in
        DispatchQueue.global(qos: .userInitiated).async {
            backendSerialLock.lock()
            defer { backendSerialLock.unlock() }

            let proc = Process()
            let py = URL(fileURLWithPath: projectRoot).appendingPathComponent(".venv/bin/python").path
            proc.executableURL = URL(fileURLWithPath: py)
            proc.arguments = ["-m", "autotrader"] + args
            proc.currentDirectoryURL = URL(fileURLWithPath: projectRoot)
            var env = ProcessInfo.processInfo.environment
            env["PYTHONPATH"] = projectRoot + "/src"
            proc.environment = env

            let outPipe = Pipe()
            proc.standardOutput = outPipe
            proc.standardError = FileHandle.nullDevice
            do {
                try proc.run()
            } catch {
                cont.resume(returning: nil)
                return
            }
            outPipe.fileHandleForWriting.closeFile()

            let done = DispatchSemaphore(value: 0)
            nonisolated(unsafe) var outData = Data()
            Thread.detachNewThread {
                outData = outPipe.fileHandleForReading.readDataToEndOfFile()
                done.signal()
            }

            if done.wait(timeout: .now() + timeout) == .timedOut {
                proc.terminate()
                usleep(300_000)
                if proc.isRunning {
                    kill(proc.processIdentifier, SIGKILL)
                }
                outPipe.fileHandleForReading.closeFile()
                cont.resume(returning: nil)
                return
            }
            proc.waitUntilExit()
            guard proc.terminationStatus == 0,
                  let snap = try? JSONDecoder().decode(T.self, from: outData) else {
                cont.resume(returning: nil)
                return
            }
            cont.resume(returning: snap)
        }
    }
}

// MARK: - Native glass + window config

struct GlassBackdrop: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        v.appearance = NSAppearance(named: .darkAqua)
        return v
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

struct WindowAccessor: NSViewRepresentable {
    @Binding var pinned: Bool
    @Binding var compact: Bool
    var contentHeight: CGFloat = 700

    func makeNSView(context: Context) -> NSView {
        let v = NSView()
        DispatchQueue.main.async { configure(v.window) }
        return v
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        configure(nsView.window)
    }

    func configure(_ win: NSWindow?) {
        guard let win else { return }
        if win.styleMask != [.borderless] { win.styleMask = [.borderless] }
        let desiredLevel: NSWindow.Level = pinned ? .floating : .normal
        if win.level != desiredLevel { win.level = desiredLevel }
        if !win.collectionBehavior.contains(.canJoinAllSpaces) {
            win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        }
        if win.backgroundColor != .clear { win.backgroundColor = .clear }
        if win.isOpaque { win.isOpaque = false }
        if !win.hasShadow { win.hasShadow = true }
        if !win.isMovableByWindowBackground { win.isMovableByWindowBackground = true }
        if win.toolbar != nil { win.toolbar = nil }
        let target = NSSize(width: 380, height: contentHeight)
        let cur = win.contentView?.frame.size ?? .zero
        let needsResize = abs(cur.width - target.width) > 0.5 || abs(cur.height - target.height) > 0.5
        if needsResize {
            guard !WindowResizeGuard.active else { return }
            WindowResizeGuard.active = true
            let pinnedTarget = target
            DispatchQueue.main.async { [weak win] in
                defer { WindowResizeGuard.active = false }
                guard let w = win else { return }
                w.contentMinSize = pinnedTarget
                w.contentMaxSize = pinnedTarget
                let oldTop = w.frame.maxY
                let oldLeft = w.frame.minX
                w.setContentSize(pinnedTarget)
                var newOrigin = NSPoint(x: oldLeft, y: oldTop - w.frame.height)
                if let sv = (w.screen ?? NSScreen.main)?.visibleFrame {
                    newOrigin.y = min(max(newOrigin.y, sv.minY + 8), sv.maxY - 8 - w.frame.height)
                }
                w.setFrameOrigin(newOrigin)
            }
        } else {
            if win.contentMinSize != target { win.contentMinSize = target }
            if win.contentMaxSize != target { win.contentMaxSize = target }
        }
    }
}

private enum WindowResizeGuard {
    static var active = false
}

// MARK: - Multi-DEX Paper Venue Models

struct VenuePaperPosition: Decodable, Identifiable {
    let id: Int
    let coin: String
    let side: String
    let size: Double
    let entry_price: Double
    let mark_price: Double
    let upnl: Double
    let roe_pct: Double
    let sl_price: Double
    let tp_price: Double
    let sl_pct: Double
    let tp_pct: Double
    let leverage: Double
    let margin_usd: Double
    let risk_usd: Double
    let mandate: String
    let age_min: Int
}

struct VenuePaperClosed: Decodable, Identifiable {
    let id: Int
    let coin: String
    let side: String
    let size: Double
    let entry_price: Double
    let exit_price: Double
    let pnl: Double
    let reason: String
    let time: String
}

struct VenuePaperSnapshot: Decodable {
    let venue: String
    let display_name: String
    let execution_mode: String
    let running: Bool
    let equity: Double
    let base_capital: Double
    let realized_pnl: Double
    let unrealized_pnl: Double
    let free_usdc: Double
    let margin_used: Double
    let open_count: Int
    let max_open_positions: Int
    let positions: [VenuePaperPosition]
    let closed: [VenuePaperClosed]
    let closed_count: Int
    let strategy: String
    let error_note: String
}

struct SimpleOkResponse: Decodable {
    let ok: Bool
}

// MARK: - ViewModel

@MainActor
final class WidgetViewModel: ObservableObject {
    @Published var snap: StatusSnapshot?
    @Published var hl: HlSnapshot?
    @Published var mode: WidgetMode {
        didSet { UserDefaults.standard.set(mode.rawValue, forKey: "widget_mode_v1") }
    }
    @Published var compact: Bool {
        didSet { UserDefaults.standard.set(compact, forKey: "widget_compact_v1") }
    }
    @Published var hlTab: Int = 0
    @Published var perpVenue: String = "hl"
    @Published var venueSnap: VenuePaperSnapshot?
    @Published var busy = false
    @Published var lastActionNote = ""
    @Published var hlWarning = ""
    @Published var pinned = true
    private var timer: Task<Void, Never>?
    private var refreshing = false
    private var hlRefreshing = false
    private var venueRefreshing = false

    static let paperVenueIds = ["dydx", "aster", "lighter"]

    init() {
        let args = CommandLine.arguments
        if let idx = args.firstIndex(of: "-mode"), idx + 1 < args.count {
            mode = args[idx + 1] == "hl" ? .hyperliquid : .polymarket
        } else {
            mode = UserDefaults.standard.string(forKey: "widget_mode_v1") == WidgetMode.hyperliquid.rawValue ? .hyperliquid : .polymarket
        }
        if args.contains("-compact") {
            compact = true
        } else if args.contains("-full") {
            compact = false
        } else {
            compact = UserDefaults.standard.bool(forKey: "widget_compact_v1")
        }
        if args.contains("-hlTab1") { hlTab = 1 }
        if args.contains("-hlTab2") { hlTab = 2 }
        if let idx = args.firstIndex(of: "-venue"), idx + 1 < args.count, Self.paperVenueIds.contains(args[idx + 1]) {
            mode = .hyperliquid
            perpVenue = args[idx + 1]
        }
    }

    func startPolling() {
        timer?.cancel()
        timer = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refresh()
                let ns: UInt64 = self.mode == .hyperliquid ? 8_000_000_000 : 5_000_000_000
                try? await Task.sleep(nanoseconds: ns)
            }
        }
    }

    func setMode(_ m: WidgetMode) {
        guard m != mode else { return }
        mode = m
        lastActionNote = ""
        Task { await self.refresh() }
    }

    func setPerpVenue(_ v: String) {
        guard v != perpVenue else { return }
        perpVenue = v
        venueSnap = nil
        lastActionNote = ""
        Task { await self.refresh() }
    }

    func refresh() async {
        if mode == .hyperliquid {
            if perpVenue != "hl" {
                guard !busy, !venueRefreshing else { return }
                venueRefreshing = true
                defer { venueRefreshing = false }
                if let s = await runBackend(args: ["venue-paper-status", "--venue", perpVenue], timeout: 25, as: VenuePaperSnapshot.self) {
                    self.venueSnap = s
                }
                return
            }
            guard !busy, !hlRefreshing else { return }
            hlRefreshing = true
            defer { hlRefreshing = false }
            if let s = await runBackend(args: ["hl-status-json"], timeout: 25, as: HlSnapshot.self) {
                self.hl = s
            }
        } else {
            guard !busy, !refreshing else { return }
            refreshing = true
            defer { refreshing = false }
            if let s = await runBackend(args: ["pm-status-json"], timeout: 25, as: StatusSnapshot.self) {
                self.snap = s
            }
        }
    }

    func dismissHistory(orderId: String? = nil) async {
        var args = ["pm-widget-action", orderId == nil ? "dismiss-all" : "dismiss"]
        if let orderId { args += ["--order-id", orderId] }
        if let s = await runBackend(args: args, timeout: 15, as: StatusSnapshot.self) {
            self.snap = s
        }
    }

    func perform(action: String) async {
        guard !busy else { return }
        busy = true
        lastActionNote = action == "toggle-on" ? "Starting live loop…" : "Cancelling open orders…"
        if let s = await runBackend(args: ["pm-widget-action", action], timeout: 60, as: StatusSnapshot.self) {
            self.snap = s
            lastActionNote = ""
        } else {
            lastActionNote = "Command failed — check terminal"
        }
        busy = false
    }

    func performHL(action: String) async {
        guard !busy else { return }
        busy = true
        hlWarning = ""
        lastActionNote = action == "toggle-on" ? "Starting HL testnet loop…" : "Flattening HL positions & stopping…"
        if let s = await runBackend(args: ["hl-widget-action", action], timeout: 45, as: HlSnapshot.self) {
            self.hl = s
            self.hlWarning = s.action_warning ?? ""
            self.lastActionNote = ""
        } else {
            self.lastActionNote = "HL command failed — check terminal"
        }
        busy = false
    }

    func performVenuePaper(action: String) async {
        guard !busy else { return }
        busy = true
        lastActionNote = action == "toggle-on" ? "Starting \(perpVenue) paper sleeve…" : "Flattening \(perpVenue) paper positions & pausing…"
        if let _: SimpleOkResponse = await runBackend(args: ["venue-paper-action", perpVenue, action], timeout: 35, as: SimpleOkResponse.self) {
            lastActionNote = ""
        } else {
            lastActionNote = "Paper venue command failed — check terminal"
        }
        busy = false
        await self.refresh()
    }
}

// MARK: - Shared primitives

func centsText(_ v: Double?) -> String {
    guard let v else { return "—" }
    let c = v * 100
    return c == c.rounded() ? "\(Int(c))¢" : String(format: "%.1f¢", c)
}

func centsExact(_ v: Double?) -> String {
    guard let v else { return "—" }
    return String(format: "%.2f¢", v * 100)
}

extension Double {
    var clean: String { self == self.rounded() ? String(Int(self)) : String(format: "%.2f", self) }
    var clean2: String { String(format: "%.2f", self) }
}

// Token icon PNGs (64x64 circular) — sources in native-widget/Icons/
private enum CoinIconAssets {
    static let b64: [String: String] = [
        "BTC": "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",
        "ETH": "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",
        "HYPE": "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",
        "NEAR": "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",
        "SOL": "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",
        "USDC": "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",
        "XMR": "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",
    ]
}

private final class CoinIconStore: ObservableObject {
    static let shared = CoinIconStore()

    @Published private var fetched: [String: NSImage] = [:]
    private let lock = NSLock()
    private var attempted: Set<String> = []
    private let ioQueue = DispatchQueue(label: "com.autotrader.coin-icons", qos: .utility, attributes: .concurrent)

    private var bundledDir: String { (projectRoot as NSString).appendingPathComponent("assets/icons/coins") }
    private var localDir: String { (projectRoot as NSString).appendingPathComponent("data/coin_icons") }

    private func candidates(for key: String) -> [String] {
        var out = [key]
        if key.hasPrefix("K"), key.count > 1 {
            let stripped = String(key.dropFirst())
            out.append(stripped)
        }
        return out
    }

    func image(for key: String) -> NSImage? {
        if let img = fetched[key] { return img }
        for cand in candidates(for: key) {
            for dir in [bundledDir, localDir] {
                let path = (dir as NSString).appendingPathComponent("\(cand).png")
                if FileManager.default.fileExists(atPath: path), let img = NSImage(contentsOfFile: path) {
                    return img
                }
            }
        }
        fetchIfNeeded(key: key)
        return nil
    }

    private func fetchIfNeeded(key: String) {
        guard key.range(of: "^[A-Z0-9_-]{1,20}$", options: .regularExpression) != nil else { return }
        lock.lock()
        if attempted.contains(key) {
            lock.unlock()
            return
        }
        attempted.insert(key)
        lock.unlock()

        ioQueue.async { [weak self] in
            guard let self = self else { return }
            let candidates = self.candidates(for: key)
            for cand in candidates {
                guard let url = URL(string: "https://app.hyperliquid.xyz/coins/\(cand).svg") else { continue }
                var req = URLRequest(url: url)
                req.timeoutInterval = 15
                var resultData: Data?
                let sem = DispatchSemaphore(value: 0)
                URLSession.shared.dataTask(with: req) { data, resp, _ in
                    defer { sem.signal() }
                    guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                          let data = data, data.count > 100, data.count < 2_000_000 else { return }
                    let ct = (http.value(forHTTPHeaderField: "Content-Type") ?? "").lowercased()
                    let head = String(data: data.prefix(1024), encoding: .utf8) ?? ""
                    guard (ct.contains("svg") || head.contains("<svg")), !head.contains("<html") else { return }
                    guard head.contains("<svg") else { return }
                    resultData = data
                }.resume()
                _ = sem.wait(timeout: .now() + 20)
                guard let svgData = resultData else { continue }
                if let img = self.rasterizeSVG(svgData, key: key, stem: cand) {
                    DispatchQueue.main.async {
                        self.fetched[key] = img
                    }
                    return
                }
            }
        }
    }

    private func rasterizeSVG(_ data: Data, key: String, stem: String) -> NSImage? {
        let fm = FileManager.default
        let tmp = NSTemporaryDirectory()
        let tmpSVG = (tmp as NSString).appendingPathComponent("autotrader_\(key)_\(UUID().uuidString.prefix(6)).svg")
        let tmpPNG = tmpSVG + ".png"
        do {
            try data.write(to: URL(fileURLWithPath: tmpSVG), options: .atomic)
            defer {
                try? fm.removeItem(atPath: tmpSVG)
                try? fm.removeItem(atPath: tmpPNG)
            }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/qlmanage")
            p.arguments = ["-t", "-s", "128", "-o", tmp, tmpSVG]
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            try p.run()
            p.waitUntilExit()
            guard p.terminationStatus == 0,
                  let pngData = try? Data(contentsOf: URL(fileURLWithPath: tmpPNG)),
                  let img = NSImage(data: pngData),
                  img.size.width > 0, img.size.height > 0 else { return nil }
            let destDir = URL(fileURLWithPath: localDir, isDirectory: true)
            try? fm.createDirectory(at: destDir, withIntermediateDirectories: true)
            let dest = destDir.appendingPathComponent("\(key).png")
            try? pngData.write(to: dest, options: .atomic)
            return img
        } catch {
            return nil
        }
    }
}

struct CoinIcon: View {
    let symbol: String
    var size: CGFloat = 24
    var customTip: String? = nil

    @ObservedObject private var store = CoinIconStore.shared

    private static let names: [String: String] = [
        "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "NEAR": "NEAR Protocol",
        "XMR": "Monero", "HYPE": "Hyperliquid", "USDC": "USD Coin", "AVAX": "Avalanche",
        "DOGE": "Dogecoin", "LINK": "Chainlink", "SUI": "Sui", "ARB": "Arbitrum",
        "OP": "Optimism", "WIF": "dogwifhat", "PEPE": "Pepe", "TIA": "Celestia",
        "INJ": "Injective", "APT": "Aptos", "AAVE": "Aave", "LTC": "Litecoin",
        "BCH": "Bitcoin Cash", "UNI": "Uniswap", "ADA": "Cardano", "XRP": "XRP",
        "BNB": "BNB", "JUP": "Jupiter", "PYTH": "Pyth Network", "ONDO": "Ondo",
        "TAO": "Bittensor", "WLD": "Worldcoin", "DYDX": "dYdX", "GMX": "GMX",
        "ENA": "Ethena", "ATOM": "Cosmos", "FIL": "Filecoin", "SEI": "Sei"
    ]

    private static let images: [String: NSImage] = {
        var out: [String: NSImage] = [:]
        for (k, s) in CoinIconAssets.b64 {
            if let d = Data(base64Encoded: s), let im = NSImage(data: d) {
                out[k] = im
            }
        }
        return out
    }()

    var body: some View {
        let key = symbol.uppercased()
        let tip = customTip ?? (Self.names[key].map { "\($0) (\(key))" } ?? key)
        Group {
            if let img = Self.images[key] ?? store.image(for: key) {
                Image(nsImage: img)
                    .resizable()
                    .interpolation(.high)
                    .scaledToFill()
            } else {
                Text(String(key.prefix(3)))
                    .font(.system(size: max(7, size * 0.36), weight: .heavy))
                    .foregroundStyle(Palette.textPrimary)
                    .frame(width: size, height: size)
                    .background(Color.white.opacity(0.12))
            }
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .help(tip)
    }
}

struct MicroLabel: View {
    let text: String
    var color: Color = Palette.textSecondary
    init(_ text: String, color: Color = Palette.textSecondary) {
        self.text = text
        self.color = color
    }
    var body: some View {
        Text(text)
            .font(.system(size: 10, weight: .semibold))
            .tracking(1.0)
            .foregroundStyle(color)
    }
}

// MARK: - Hover & press interaction primitives

struct PressScaleStyle: ButtonStyle {
    var scale: CGFloat = 0.97
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

struct IconActionButton: View {
    let icon: String
    var tint: Color = Palette.textTertiary
    var hoverTint: Color? = nil
    var hoverBg: Color = Color.white.opacity(0.10)
    var size: CGFloat = 26
    var help: String = ""
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: size * 0.42, weight: .semibold))
                .foregroundStyle(hovered ? (hoverTint ?? Palette.textPrimary) : tint)
                .frame(width: size, height: size)
                .background(hovered ? hoverBg : Color.clear, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                .contentShape(Rectangle())
        }
        .buttonStyle(PressScaleStyle(scale: 0.88))
        .onHover { h in hovered = h }
        .animation(.easeOut(duration: 0.13), value: hovered)
        .help(help)
    }
}

struct CapsuleTextButton: View {
    let title: String
    let help: String
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(hovered ? Palette.textPrimary : Palette.textSecondary)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(Color.white.opacity(hovered ? 0.13 : 0.07), in: Capsule())
                .overlay(Capsule().stroke(Color.white.opacity(hovered ? 0.20 : 0.06), lineWidth: 0.5))
        }
        .buttonStyle(PressScaleStyle(scale: 0.95))
        .onHover { h in hovered = h }
        .animation(.easeOut(duration: 0.13), value: hovered)
        .help(help)
    }
}

struct TabButtonView: View {
    let title: String
    let count: Int?
    let selected: Bool
    var accent: Color = Palette.accent
    var fontSize: CGFloat = 12
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Text(title)
                    .font(.system(size: fontSize, weight: .semibold))
                    .foregroundStyle(selected || hovered ? Palette.textPrimary : Palette.textSecondary)
                if let count {
                    Text("\(count)")
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundStyle(selected ? accent : Palette.textSecondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(selected ? accent.opacity(0.16) : Color.white.opacity(hovered ? 0.10 : 0.06))
                        .clipShape(Capsule())
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 7.5)
            .background(
                selected
                    ? AnyShapeStyle(LinearGradient(colors: [Color.white.opacity(0.16), Color.white.opacity(0.11)], startPoint: .top, endPoint: .bottom))
                    : AnyShapeStyle(Color.white.opacity(hovered ? 0.08 : 0.0))
            )
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(PressScaleStyle(scale: 0.98))
        .onHover { h in hovered = h }
        .animation(.easeOut(duration: 0.14), value: hovered)
    }
}

struct HairlineProgress: View {
    let used: Int
    let cap: Int
    var accent: Color = Palette.accent
    var fillFraction: Double? = nil

    private var fraction: Double {
        if let fillFraction { return min(1.0, max(0.0, fillFraction)) }
        return cap > 0 ? min(1.0, max(0.0, Double(used) / Double(cap))) : 0
    }

    var body: some View {
        ZStack(alignment: .leading) {
            Capsule().fill(Color.white.opacity(0.08)).frame(height: 4)
            GeometryReader { geo in
                Capsule()
                    .fill(LinearGradient(colors: [accent.opacity(0.85), accent], startPoint: .leading, endPoint: .trailing))
                    .frame(width: max(fraction > 0 ? 4 : 0, geo.size.width * fraction), height: 4)
            }
            .frame(height: 4)
        }
    }
}

// MARK: - Bento surface + league & outcome badges

private struct BentoSurface: ViewModifier {
    var radius: CGFloat = 14
    var hoverable: Bool = true
    var tint: Color? = nil
    @State private var hovered = false

    private var isHovered: Bool { hoverable && hovered }

    func body(content: Content) -> some View {
        content
            .background(
                ZStack {
                    LinearGradient(
                        colors: isHovered
                            ? [Color.white.opacity(0.12), Color.white.opacity(0.065)]
                            : [Color.white.opacity(0.09), Color.white.opacity(0.05)],
                        startPoint: .topLeading, endPoint: .bottomTrailing
                    )
                    if let tint {
                        LinearGradient(colors: [tint.opacity(isHovered ? 0.11 : 0.075), tint.opacity(0.015)], startPoint: .topLeading, endPoint: .bottomTrailing)
                    }
                }
            )
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .strokeBorder(
                        LinearGradient(
                            colors: [
                                (tint ?? Color.white).opacity(isHovered ? 0.34 : (tint != nil ? 0.28 : 0.18)),
                                (tint ?? Color.white).opacity(0.08),
                            ],
                            startPoint: .topLeading, endPoint: .bottomTrailing
                        ),
                        lineWidth: 1
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
            .onHover { h in if hoverable { hovered = h } }
            .animation(.easeOut(duration: 0.15), value: hovered)
    }
}

extension View {
    func bentoSurface(radius: CGFloat = 14, hoverable: Bool = true, tint: Color? = nil) -> some View {
        modifier(BentoSurface(radius: radius, hoverable: hoverable, tint: tint))
    }
}

// MARK: - Status-driven bet card (LIVE red breathing vs BIDDING blue-grey)

struct OpenBetCardView: View {
    let b: BetRow
    @State private var hovered = false
    @State private var breathing = false

    private var isLivePos: Bool { (b.size_matched ?? 0) > 0 || b.status == "FILLED" }

    private var borderColors: [Color] {
        if isLivePos {
            return [
                Palette.danger.opacity(breathing ? 0.98 : 0.48),
                Color(red: 1.0, green: 0.52, blue: 0.30).opacity(breathing ? 0.55 : 0.92),
                Palette.danger.opacity(breathing ? 0.90 : 0.42),
            ]
        }
        return [
            Palette.bidding.opacity(hovered ? 0.80 : 0.52),
            Color(red: 0.64, green: 0.72, blue: 0.84).opacity(hovered ? 0.50 : 0.26),
        ]
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            LeagueBadge(league: b.league, size: 34)
                .padding(.top, 2)

            VStack(alignment: .leading, spacing: 8) {
                Text(b.question ?? "—")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(Palette.textPrimary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .layoutPriority(1)
                HStack(spacing: 7) {
                    OutcomePill(outcome: b.outcome, price: b.price)
                    Text((b.size_matched ?? 0) > 0 ? "\((b.size_matched ?? 0).clean)/\((b.shares ?? 0).clean) sh" : "\((b.shares ?? 0).clean) sh")
                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textPrimary.opacity(0.88))
                        .lineLimit(1)
                        .fixedSize()
                    Text("$\(String(format: "%.2f", b.stake ?? 0))")
                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                        .lineLimit(1)
                        .fixedSize()
                }
            }

            Spacer(minLength: 4)

            VStack(alignment: .trailing, spacing: 4) {
                HStack(spacing: 4.5) {
                    Circle()
                        .fill(isLivePos ? Palette.danger : Palette.bidding)
                        .frame(width: 5, height: 5)
                        .opacity(isLivePos ? (breathing ? 1.0 : 0.45) : 1.0)
                    Text(isLivePos ? "LIVE" : "BIDDING")
                        .font(.system(size: 8.5, weight: .bold))
                        .tracking(0.8)
                        .foregroundStyle(isLivePos ? Palette.danger : Palette.bidding)
                }
                VStack(alignment: .trailing, spacing: 1) {
                    Text("\(centsExact(b.price))→\(centsExact(b.best_bid))")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.textPrimary)
                        .fixedSize()
                        .help("Our entry bid \(centsExact(b.price)) → current market best bid \(centsExact(b.best_bid)) (both market prices, not model fair)")
                    Text("ENTRY → MKT BID")
                        .font(.system(size: 7, weight: .semibold))
                        .tracking(0.4)
                        .foregroundStyle(Palette.textTertiary)
                }
                if b.model_prob != nil {
                    Text("FAIR \(centsExact(b.model_prob))")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.live)
                        .fixedSize()
                        .help("External bookmaker sharp fair \(centsExact(b.model_prob)) — pre-match take-profit triggers on price rising to sharp fair / +30% from entry, or +5¢ above fair")
                }
                if let spr = b.spread {
                    Text("ASK \(centsExact(b.best_ask)) · \(centsExact(spr))")
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(spr > 0.03 ? Palette.accent : Palette.textSecondary)
                        .fixedSize()
                        .padding(.horizontal, 5)
                        .padding(.vertical, 2)
                        .background(Color.white.opacity(0.08))
                        .clipShape(RoundedRectangle(cornerRadius: 4))
                        .help("Best ask \(centsExact(b.best_ask)) · spread \(centsExact(spr)) (best bid \(centsExact(b.best_bid)) / best ask \(centsExact(b.best_ask)))")
                } else {
                    Text("ASK \(centsExact(b.best_ask))")
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                        .fixedSize()
                }
                if (b.sold_shares ?? 0) > 0 {
                    let gain = (b.sale_proceeds ?? 0) - (b.sold_shares ?? 0) * (b.price ?? 0)
                    Text("TP \(String(format: "%+.2f", gain))")
                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(gain >= 0 ? Palette.live : Palette.danger)
                        .fixedSize()
                        .help("Partial take-profit: sold \((b.sold_shares ?? 0).clean) sh for $\((b.sale_proceeds ?? 0).clean2)")
                }
            }
        }
        .padding(12)
        .background(
            LinearGradient(
                colors: hovered
                    ? [Color.white.opacity(0.12), Color.white.opacity(0.065)]
                    : [Color.white.opacity(0.088), Color.white.opacity(0.05)],
                startPoint: .topLeading, endPoint: .bottomTrailing
            )
        )
        .clipShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .strokeBorder(
                    LinearGradient(colors: borderColors, startPoint: .topLeading, endPoint: .bottomTrailing),
                    lineWidth: isLivePos ? 1.2 : (hovered ? 1.4 : 1.1)
                )
        )
        .overlay(
            ZStack {
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(Palette.danger.opacity(0.065))
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .strokeBorder(Palette.danger.opacity(0.95), lineWidth: 1.4)
            }
            .shadow(color: Palette.danger.opacity(0.35), radius: 6)
            .opacity(isLivePos && breathing ? 1 : 0)
            .allowsHitTesting(false)
        )
        .animation(isLivePos ? .easeInOut(duration: 1.7).repeatForever(autoreverses: true) : .default, value: breathing)
        .contentShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
        .onHover { h in hovered = h }
        .onAppear {
            guard isLivePos, !breathing else { return }
            breathing = true
        }
        .animation(.easeOut(duration: 0.15), value: hovered)
    }
}

private final class IconCache {
    static let shared = IconCache()
    private let cache = NSCache<NSString, NSImage>()
    func image(forFile file: String) -> NSImage? {
        let key = file as NSString
        if let img = cache.object(forKey: key) { return img }
        let base = URL(fileURLWithPath: projectRoot)
        let bundled = base.appendingPathComponent("assets/icons").appendingPathComponent(file).path
        let local = base.appendingPathComponent("data/icons").appendingPathComponent(file).path
        guard let img = NSImage(contentsOfFile: bundled) ?? NSImage(contentsOfFile: local) else { return nil }
        cache.setObject(img, forKey: key)
        return img
    }
}

struct LeagueBadge: View {
    let league: String?
    var size: CGFloat = 40

    private struct Spec {
        let file: String?
        let label: String
        let bg: Color
        let fitScale: CGFloat
        let pad: CGFloat
        let accent: Color
    }

    private var spec: Spec {
        let l = (league ?? "").lowercased()
        if l.contains("epl") || l.contains("premier") {
            return Spec(file: "epl.jpg", label: "EPL", bg: Color.white, fitScale: 1.0, pad: 0, accent: Color(red: 0.37, green: 0.16, blue: 0.51))
        }
        if l.contains("laliga") || l.contains("la liga") || l.contains("la-liga") || l.hasPrefix("lal") {
            return Spec(file: "laliga.png", label: "LL", bg: Color.white, fitScale: 1.0, pad: 0, accent: Color(red: 0.93, green: 0.23, blue: 0.30))
        }
        if l.contains("ucl") || l.contains("champions") {
            return Spec(file: "ucl.png", label: "UCL", bg: Color(red: 0.03, green: 0.08, blue: 0.33), fitScale: 1.42, pad: 0, accent: Color(red: 0.25, green: 0.52, blue: 1.0))
        }
        if l.contains("atp") || l.contains("tennis") {
            return Spec(file: "atp.jpg", label: "ATP", bg: Color(red: 0.03, green: 0.09, blue: 0.15), fitScale: 1.32, pad: 0, accent: Color(red: 0.73, green: 0.89, blue: 0.32))
        }
        let raw = (league ?? "PM").uppercased()
        return Spec(file: nil, label: String(raw.prefix(3)), bg: Color.white.opacity(0.08), fitScale: 1.0, pad: 0, accent: Palette.accent)
    }

    var body: some View {
        ZStack {
            spec.bg
            if let file = spec.file, let img = IconCache.shared.image(forFile: file) {
                Image(nsImage: img)
                    .resizable()
                    .scaledToFit()
                    .scaleEffect(spec.fitScale)
                    .padding(spec.pad)
            } else {
                Text(spec.label)
                    .font(.system(size: size * 0.26, weight: .bold))
                    .tracking(0.5)
                    .foregroundStyle(spec.accent)
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: size * 0.25, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: size * 0.25, style: .continuous)
                .stroke(Color.black.opacity(0.18), lineWidth: 0.5)
        )
    }
}

struct OutcomePill: View {
    let outcome: String?
    let price: Double?

    private var isNo: Bool {
        (outcome ?? "").lowercased() == "no"
    }

    private var tint: Color { isNo ? Palette.danger : Palette.live }

    var body: some View {
        Text("\(outcome ?? "Yes") \(centsExact(price))")
            .font(.system(size: 10, weight: .semibold))
            .monospacedDigit()
            .lineLimit(1)
            .fixedSize()
            .foregroundStyle(tint)
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(tint.opacity(0.15))
            .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
    }
}

// MARK: - Sparkline

func fmtPrice(_ v: Double) -> String {
    let decimals: Int = v >= 1000 ? 0 : (v >= 100 ? 2 : (v >= 10 ? 3 : 4))
    let f = NumberFormatter()
    f.numberStyle = .decimal
    f.groupingSeparator = ","
    f.decimalSeparator = "."
    f.maximumFractionDigits = decimals
    f.minimumFractionDigits = decimals
    return f.string(from: NSNumber(value: v)) ?? String(format: "%.\(decimals)f", v)
}

struct SparklineView: View {
    let values: [Double]
    let color: Color

    var body: some View {
        GeometryReader { geo in
            if values.count > 1 {
                let minV = values.min() ?? 0
                let maxV = values.max() ?? 1
                let span = max(maxV - minV, 1e-9)
                let pts: [CGPoint] = values.enumerated().map { i, v in
                    let x = geo.size.width * CGFloat(i) / CGFloat(values.count - 1)
                    let y = (geo.size.height - 3) - (geo.size.height - 4) * CGFloat((v - minV) / span) + 1.5
                    return CGPoint(x: x, y: y)
                }
                let line = Path { p in
                    p.move(to: pts[0])
                    for pt in pts.dropFirst() { p.addLine(to: pt) }
                }
                let area = Path { p in
                    p.move(to: CGPoint(x: pts[0].x, y: geo.size.height))
                    for pt in pts { p.addLine(to: pt) }
                    p.addLine(to: CGPoint(x: pts[pts.count - 1].x, y: geo.size.height))
                    p.closeSubpath()
                }
                area.fill(LinearGradient(colors: [color.opacity(0.26), color.opacity(0.0)], startPoint: .top, endPoint: .bottom))
                line.stroke(color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
            } else {
                Rectangle().fill(Color.clear)
            }
        }
    }
}

// MARK: - Main View

struct AutoTraderWidgetView: View {
    @StateObject private var vm = WidgetViewModel()
    @State private var tab: Int = CommandLine.arguments.contains("-historyTab") ? 1 : 0
    @State private var confirmingKill = false
    @State private var killHovered = false

    private var isHL: Bool { vm.mode == .hyperliquid }
    private var isPaperVenue: Bool { isHL && vm.perpVenue != "hl" }
    private var theme: ThemeSpec { isHL ? .hl : .pm }

    private var isLiveRunning: Bool {
        guard let s = vm.snap else { return false }
        return !s.stopped && !s.halted && s.automation.running
    }

    private var statusLabel: String {
        if isPaperVenue {
            guard let s = vm.venueSnap else { return "LOADING" }
            return s.running ? "PAPER" : "STOPPED"
        }
        if isHL {
            guard let s = vm.hl else { return "LOADING" }
            if s.halted { return "HALTED" }
            if s.automation.running { return "LIVE" }
            if !s.positions.isEmpty { return "SL/TP ONLY" }
            if s.stopped { return "STOPPED" }
            return "IDLE"
        }
        guard let s = vm.snap else { return "LOADING" }
        if s.halted { return "HALTED" }
        if s.stopped { return "STOPPED" }
        if s.automation.running { return "LIVE" }
        return "IDLE"
    }

    private var statusColor: Color {
        if isPaperVenue {
            return (vm.venueSnap?.running ?? false) ? theme.accent : Palette.textTertiary
        }
        if isHL {
            guard let s = vm.hl else { return Palette.textTertiary }
            if s.halted { return Palette.danger }
            if s.automation.running { return theme.accent }
            if !s.positions.isEmpty { return Palette.warn }
            return Palette.textTertiary
        }
        guard let s = vm.snap else { return Palette.textTertiary }
        if s.halted || s.stopped { return Palette.danger }
        if s.automation.running { return Palette.live }
        return Palette.accent
    }

    private var pmStatusColor: Color {
        guard let s = vm.snap else { return Palette.textTertiary }
        if s.halted || s.stopped { return Palette.danger }
        return s.automation.running ? Palette.live : Palette.textTertiary
    }

    private var hlStatusColor: Color {
        guard let s = vm.hl else { return Palette.textTertiary }
        if s.halted { return Palette.danger }
        if s.automation.running { return theme.accent }
        return !s.positions.isEmpty ? Palette.warn : Palette.textTertiary
    }

    private var rootHeight: CGFloat {
        if vm.compact {
            if isHL || isPaperVenue { return 430 }
            let n = min(max(vm.snap?.open_bets.count ?? 0, 1), 8)
            return min(545, max(300, 172 + CGFloat(n) * 47))
        }
        if !isHL && !isPaperVenue && tab == 0, let bets = vm.snap?.open_bets, !bets.isEmpty {
            let n = min(bets.count, 8)
            let needed = 470 + CGFloat(n) * 108
            let cap = max(700, min(1040, (NSScreen.screens.first?.visibleFrame.height ?? 1130) - 90))
            return min(cap, max(700, needed))
        }
        return 700
    }

    var body: some View {
        ZStack {
            GlassBackdrop()
            LinearGradient(
                colors: [theme.bgTop.opacity(0.86), theme.bgBottom.opacity(0.94)],
                startPoint: .topLeading, endPoint: .bottomTrailing
            )
            RadialGradient(
                colors: [theme.accent.opacity(isHL ? 0.20 : 0.24), Color.clear],
                center: UnitPoint(x: 0.08, y: 0.0),
                startRadius: 0, endRadius: 380
            )
            RadialGradient(
                colors: [theme.glowBottom, Color.clear],
                center: UnitPoint(x: 1.0, y: 1.0),
                startRadius: 0, endRadius: 340
            )
            VStack(spacing: 0) {
                headerBar
                    .padding(.top, 12)
                    .padding(.bottom, 9)
                HStack(spacing: 8) {
                    modeSwitcher
                    densitySwitcher
                }
                .padding(.horizontal, 18)
                .padding(.bottom, isHL ? 8 : 9)
                if isHL {
                    perpVenueSwitcher
                        .padding(.horizontal, 18)
                        .padding(.bottom, 7)
                }
                if isPaperVenue {
                    venuePaperContent
                } else if vm.compact {
                    compactContent
                } else if isHL {
                    hlContent
                } else {
                    pmContent
                }
            }
            .frame(maxHeight: .infinity, alignment: .top)
        }
        .frame(width: 380, height: rootHeight)
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(
                    LinearGradient(
                        colors: [theme.accent.opacity(0.38), Color.white.opacity(0.06), theme.accent.opacity(0.20)],
                        startPoint: .topLeading, endPoint: .bottomTrailing
                    ),
                    lineWidth: 1
                )
        )
        .background(WindowAccessor(pinned: $vm.pinned, compact: $vm.compact, contentHeight: rootHeight))
        .animation(.easeInOut(duration: 0.25), value: vm.mode)
        .animation(.easeInOut(duration: 0.22), value: vm.compact)
        .animation(.easeInOut(duration: 0.18), value: confirmingKill)
        .task {
            vm.startPolling()
            if CommandLine.arguments.contains("-settings") {
                SettingsWindowController.shared.show()
            }
        }
    }

    // MARK: Header & mode switcher

    private var headerBar: some View {
        HStack(spacing: 6) {
            RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                .fill(theme.gradient)
                .frame(width: 9, height: 9)
            Text(isHL ? "HYPERLIQUID" : "AUTOTRADER")
                .font(.system(size: 11.5, weight: .bold))
                .tracking(1.4)
                .lineLimit(1)
                .fixedSize()
                .foregroundStyle(Palette.textPrimary)

            if isHL {
                Text("MOCK USDC")
                    .font(.system(size: 7.5, weight: .heavy))
                    .tracking(0.4)
                    .lineLimit(1)
                    .fixedSize()
                    .foregroundStyle(theme.accent)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 2)
                    .background(theme.accent.opacity(0.16), in: Capsule())
            } else {
                Text("REAL $")
                    .font(.system(size: 8, weight: .heavy))
                    .tracking(0.6)
                    .lineLimit(1)
                    .fixedSize()
                    .foregroundStyle(Color.white)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 2)
                    .background(theme.accent.opacity(0.85), in: Capsule())
            }

            killSwitchPill

            Spacer()

            IconActionButton(
                icon: "gearshape",
                tint: Palette.textSecondary,
                hoverTint: theme.accent,
                size: 24,
                help: "Settings & Keychain key setup"
            ) {
                SettingsWindowController.shared.show()
            }

            IconActionButton(
                icon: "arrow.clockwise",
                tint: Palette.textSecondary,
                hoverTint: theme.accent,
                size: 24,
                help: "Refresh now"
            ) {
                Task { await vm.refresh() }
            }

            IconActionButton(
                icon: vm.pinned ? "pin.fill" : "pin",
                tint: vm.pinned ? theme.accent : Palette.textSecondary,
                size: 24,
                help: "Pin always on top"
            ) {
                vm.pinned.toggle()
            }

            IconActionButton(
                icon: "xmark",
                tint: Palette.textSecondary,
                hoverTint: Color.white,
                hoverBg: Palette.danger.opacity(0.25),
                size: 24,
                help: "Close widget (bots keep running)"
            ) {
                NSApplication.shared.terminate(nil)
            }
        }
        .padding(.horizontal, 18)
    }

    // MARK: Kill switch pill & density switch

    private var killIsRunning: Bool {
        if isPaperVenue { return vm.venueSnap?.running ?? false }
        if isHL { return vm.hl?.automation.running ?? false }
        return (vm.snap?.automation.running ?? false) && !(vm.snap?.stopped ?? false)
    }

    private var killPillColor: Color {
        if confirmingKill { return Palette.danger }
        return statusColor
    }

    private var killSwitchPill: some View {
        Button {
            guard !vm.busy else { return }
            if confirmingKill {
                confirmingKill = false
                Task {
                    if isPaperVenue { await vm.performVenuePaper(action: "toggle-off") }
                    else if isHL { await vm.performHL(action: "toggle-off") }
                    else { await vm.perform(action: "toggle-off") }
                }
            } else if killIsRunning || (isHL && !isPaperVenue && (vm.hl?.halted ?? false)) || (!isHL && (vm.snap?.halted ?? false)) {
                confirmingKill = true
            } else {
                Task {
                    if isPaperVenue { await vm.performVenuePaper(action: "toggle-on") }
                    else if isHL { await vm.performHL(action: "toggle-on") }
                    else { await vm.perform(action: "toggle-on") }
                }
            }
        } label: {
            HStack(spacing: 4.5) {
                if vm.busy {
                    ProgressView().controlSize(.mini).scaleEffect(0.6).frame(width: 10, height: 10)
                } else if confirmingKill {
                    RoundedRectangle(cornerRadius: 1.5, style: .continuous).fill(Color.white).frame(width: 7, height: 7)
                } else if killIsRunning && killHovered {
                    Image(systemName: "power").font(.system(size: 8.5, weight: .black))
                } else if !killIsRunning {
                    Image(systemName: "play.fill").font(.system(size: 7.5, weight: .bold))
                } else {
                    Circle().fill(killPillColor).frame(width: 5, height: 5)
                }
                Text(confirmingKill ? "STOP?" : statusLabel)
                    .font(.system(size: confirmingKill ? 8.5 : 9.5, weight: confirmingKill ? .heavy : .semibold))
                    .tracking(0.7)
                    .lineLimit(1)
                    .foregroundStyle(confirmingKill ? Color.white : killPillColor)
            }
            .fixedSize()
            .padding(.horizontal, 7)
            .padding(.vertical, 4)
            .background(
                (confirmingKill ? Palette.danger : killPillColor.opacity(killHovered && killIsRunning ? 0.24 : 0.12)),
                in: Capsule()
            )
            .overlay(Capsule().stroke((confirmingKill ? Palette.danger : killPillColor).opacity(confirmingKill ? 0.9 : 0.30), lineWidth: 0.8))
            .contentShape(Capsule())
        }
        .buttonStyle(PressScaleStyle(scale: 0.95))
        .disabled(vm.busy)
        .onHover { h in killHovered = h }
        .task(id: confirmingKill) {
            guard confirmingKill else { return }
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            if !Task.isCancelled { confirmingKill = false }
        }
        .help(
            confirmingKill
                ? (isPaperVenue
                    ? "CONFIRM STOP: click again within 4s to flatten \(vm.perpVenue) PAPER positions ($0 real money) and pause the sleeve."
                    : "CONFIRM STOP: click again within 4s to \(isHL ? "flatten positions and stop HL testnet loop" : "cancel open bids and stop real PM bot"). Click away to cancel.")
                : (killIsRunning
                    ? (isPaperVenue
                        ? "Paper sleeve kill switch (only \(vm.perpVenue) paper; real bots unaffected). Click twice to flatten & stop."
                        : "Kill switch: click to arm STOP (then click again to confirm). \(isHL ? "Flattens testnet positions & stops loop." : "Cancels bids & stops real bot.")")
                    : "Paper sleeve paused — click to start simulated trading (zero real orders).")
        )
    }

    // MARK: Multi-DEX paper venue switcher & content

    private static let paperVenueMeta: [(id: String, label: String)] = [
        ("hl", "HL Testnet"), ("dydx", "dYdX"), ("aster", "Aster"), ("lighter", "Lighter")
    ]

    private var perpVenueSwitcher: some View {
        HStack(spacing: 3) {
            ForEach(Self.paperVenueMeta, id: \.id) { item in
                let sel = vm.perpVenue == item.id
                Button {
                    withAnimation(.easeOut(duration: 0.18)) { vm.setPerpVenue(item.id) }
                } label: {
                    Text(item.label)
                        .font(.system(size: 9.5, weight: sel ? .bold : .semibold))
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                        .foregroundStyle(sel ? Color(red: 0.01, green: 0.13, blue: 0.08) : Palette.textSecondary)
                        .frame(maxWidth: .infinity)
                        .frame(height: 22)
                        .background(
                            sel ? AnyShapeStyle(LinearGradient(colors: [theme.btnOnTop, theme.btnOnBottom], startPoint: .topLeading, endPoint: .bottomTrailing)) : AnyShapeStyle(Color.clear)
                        )
                        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                        .contentShape(Rectangle())
                }
                .buttonStyle(PressScaleStyle(scale: 0.97))
                .help(item.id == "hl" ? "Hyperliquid testnet mock orders (official testnet exchange)" : "\(item.label) perpetuals — real-time public market data with simulated paper fills ($0 real money, no API keys)")
            }
        }
        .padding(3)
        .background(Color.black.opacity(0.30), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(theme.accent.opacity(0.22), lineWidth: 0.8))
    }

    @ViewBuilder
    private var venuePaperContent: some View {
        let s = vm.venueSnap
        VStack(spacing: 7) {
            VStack(spacing: 6) {
                HStack {
                    MicroLabel("\(s?.display_name.uppercased() ?? vm.perpVenue.uppercased()) · SIMULATED PERPS", color: theme.accent.opacity(0.95))
                    Spacer()
                    Text("PAPER · $0 REAL")
                        .font(.system(size: 8, weight: .heavy))
                        .tracking(0.4)
                        .foregroundStyle(Color(red: 0.01, green: 0.13, blue: 0.08))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(theme.accent, in: Capsule())
                }
                HStack(alignment: .lastTextBaseline) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(String(format: "$%.2f", s?.equity ?? 0))
                            .font(.system(size: vm.compact ? 24 : 30, weight: .semibold))
                            .monospacedDigit()
                            .foregroundStyle(Palette.textPrimary)
                        Text("mock equity · \(Int(s?.base_capital ?? 1000)) base")
                            .font(.system(size: 8.5, weight: .medium))
                            .foregroundStyle(Palette.textTertiary)
                    }
                    Spacer()
                    VStack(alignment: .trailing, spacing: 2) {
                        Text("NET PNL")
                            .font(.system(size: 8, weight: .bold))
                            .foregroundStyle(Palette.textSecondary)
                        let net = (s?.realized_pnl ?? 0) + (s?.unrealized_pnl ?? 0)
                        Text(String(format: "%+.2f", net))
                            .font(.system(size: 14, weight: .bold, design: .monospaced))
                            .foregroundStyle(net >= 0 ? theme.accent : Palette.danger)
                    }
                }
                Rectangle().fill(Palette.hairline).frame(height: 1)
                HStack(spacing: 0) {
                    compactStatUsdc("FREE", String(format: "$%.2f", s?.free_usdc ?? 0), "Free simulated USDC margin")
                    verticalDivider
                    compactStat("MARGIN", String(format: "$%.2f", s?.margin_used ?? 0), Palette.textPrimary)
                    verticalDivider
                    compactStat("uPnL", String(format: "%+.2f", s?.unrealized_pnl ?? 0), (s?.unrealized_pnl ?? 0) >= 0 ? theme.accent : Palette.danger)
                    verticalDivider
                    compactStat("REALIZED", String(format: "%+.2f", s?.realized_pnl ?? 0), (s?.realized_pnl ?? 0) >= 0 ? theme.accent : Palette.danger)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, vm.compact ? 7 : 9)
            .bentoSurface(radius: 13, tint: theme.accent)
            .padding(.horizontal, 14)

            if !vm.lastActionNote.isEmpty {
                Text(vm.lastActionNote)
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(theme.accent)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
            }
            if let err = s?.error_note, !err.isEmpty {
                Text("Market data warning: \(err)")
                    .font(.system(size: 8.5, weight: .medium))
                    .foregroundStyle(Palette.warn)
                    .lineLimit(1)
                    .padding(.horizontal, 16)
            }

            if !vm.compact {
                Text("\(s?.strategy ?? "Loading strategy…") · live public mids, paper fills")
                    .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 7))
                    .padding(.horizontal, 14)
            }

            HStack(spacing: 5) {
                MicroLabel("OPEN POSITIONS", color: Palette.textSecondary)
                Text("\(s?.open_count ?? 0)/\(s?.max_open_positions ?? 4)")
                    .font(.system(size: 9, weight: .heavy, design: .monospaced))
                    .foregroundStyle(theme.accent)
                Spacer()
                Text(s?.running == true ? "loop running" : "paused (SL/TP still watched)")
                    .font(.system(size: 8.5, weight: .medium))
                    .foregroundStyle(Palette.textTertiary)
            }
            .padding(.horizontal, 15)

            ScrollView(showsIndicators: false) {
                VStack(spacing: 5) {
                    if let s, s.positions.isEmpty {
                        HStack(spacing: 7) {
                            Image(systemName: s.running ? "dot.radiowaves.left.and.right" : "pause.circle").font(.system(size: 12)).foregroundStyle(theme.accent)
                            Text(s.running ? "Scanning closed candles for setups…" : "Paused — click PAPER pill in header to resume")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(Palette.textSecondary)
                            Spacer()
                        }
                        .padding(10)
                        .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
                    } else if s != nil {
                        ForEach(s!.positions) { p in paperPosRow(p, compact: vm.compact) }
                    } else {
                        HStack {
                            ProgressView().controlSize(.small)
                            Text("Fetching \(vm.perpVenue) public market data…").font(.system(size: 10)).foregroundStyle(Palette.textSecondary)
                        }
                        .padding(14)
                    }
                }
                .frame(width: 352)
            }
            .frame(width: 352)
            .frame(height: vm.compact ? 102 : 224, alignment: .top)
            .frame(maxWidth: .infinity)

            if let s {
                HStack {
                    MicroLabel("RECENT CLOSED", color: Palette.textTertiary)
                    Spacer()
                    Text("\(s.closed_count) total closed")
                        .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                }
                .frame(width: 352)
                .frame(maxWidth: .infinity)
                if s.closed.isEmpty {
                    HStack {
                        Text("None yet — every position carries a hard SL & locked TP").font(.system(size: 9, weight: .medium)).foregroundStyle(Palette.textSecondary)
                        Spacer()
                    }
                    .frame(width: 352)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(Color.white.opacity(0.03), in: RoundedRectangle(cornerRadius: 7))
                    .frame(maxWidth: .infinity)
                } else {
                    VStack(spacing: 4) {
                        ForEach(Array(s.closed.prefix(vm.compact ? 1 : 5))) { c in
                            HStack(spacing: 6) {
                                Circle().fill(c.pnl >= 0 ? theme.accent : Palette.danger).frame(width: 5, height: 5)
                                Text(c.coin).font(.system(size: 9.5, weight: .bold)).foregroundStyle(Palette.textPrimary).frame(width: 36, alignment: .leading)
                                Text(c.reason.replacingOccurrences(of: "_", with: " ")).font(.system(size: 8.5, weight: .medium)).foregroundStyle(Palette.textSecondary).lineLimit(1)
                                Spacer(minLength: 4)
                                Text(String(format: "%+.2f", c.pnl)).font(.system(size: 9.5, weight: .semibold, design: .monospaced)).foregroundStyle(c.pnl >= 0 ? theme.accent : Palette.danger)
                                Text(c.time).font(.system(size: 8, design: .monospaced)).foregroundStyle(Palette.textTertiary)
                            }
                            .frame(width: 332)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Color.white.opacity(0.03), in: RoundedRectangle(cornerRadius: 6))
                        }
                    }
                    .frame(width: 352)
                    .frame(maxWidth: .infinity)
                }
            }
        }
        .frame(width: 380)
        .padding(.bottom, 6)
    }

    private func paperPosRow(_ p: VenuePaperPosition, compact: Bool) -> some View {
        let long = p.side == "BUY"
        let sideColor = long ? theme.accent : Palette.danger
        return HStack(spacing: 8) {
            CoinIcon(symbol: p.coin, size: 24, customTip: "\(p.coin) on \(vm.venueSnap?.display_name ?? vm.perpVenue) · SL \(fmtPrice(p.sl_price)) / TP \(fmtPrice(p.tp_price))")
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 4) {
                    Text(long ? "LONG" : "SHORT")
                        .font(.system(size: 7.5, weight: .heavy))
                        .foregroundStyle(sideColor)
                        .padding(.horizontal, 4)
                        .padding(.vertical, 1)
                        .background(sideColor.opacity(0.15), in: RoundedRectangle(cornerRadius: 3))
                    Text("\(Int(p.leverage))x").font(.system(size: 8, weight: .bold, design: .monospaced)).foregroundStyle(Palette.textSecondary)
                    Text(p.coin).font(.system(size: 9.5, weight: .bold)).foregroundStyle(Palette.textPrimary)
                }
                Text("SL \(fmtPrice(p.sl_price)) · TP \(fmtPrice(p.tp_price))")
                    .font(.system(size: 8, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 2) {
                Text(String(format: "%+.3f", p.upnl))
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundStyle(p.upnl >= 0 ? theme.accent : Palette.danger)
                    .lineLimit(1)
                Text("@ \(fmtPrice(p.mark_price)) · ROE \(String(format: "%+.1f", p.roe_pct))%")
                    .font(.system(size: 7.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }
            .frame(width: 118, alignment: .trailing)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, compact ? 5 : 6)
        .frame(width: 352)
        .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
        .help("\(p.coin) \(p.side) \(String(format: "%.5g", p.size)) @ \(fmtPrice(p.entry_price))\nSL \(fmtPrice(p.sl_price)) (\(String(format: "%+.2f", p.sl_pct))% from entry) · TP \(fmtPrice(p.tp_price)) (\(String(format: "%+.2f", p.tp_pct))%)\nMargin $\(String(format: "%.2f", p.margin_usd)) · risk $\(String(format: "%.2f", p.risk_usd)) · \(p.age_min)m old · simulated paper position")
    }

    private var densitySwitcher: some View {
        HStack(spacing: 2) {
            densitySegment(title: "Full", isOn: !vm.compact) {
                withAnimation(.easeOut(duration: 0.2)) { vm.compact = false }
            }
            densitySegment(title: "Compact", isOn: vm.compact) {
                withAnimation(.easeOut(duration: 0.2)) { vm.compact = true }
            }
        }
        .padding(3)
        .frame(width: 106, height: 36)
        .background(Color.black.opacity(0.30), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(theme.accent.opacity(0.24), lineWidth: 0.8))
    }

    private func densitySegment(title: String, isOn: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 9, weight: .bold))
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .foregroundStyle(isOn ? (isHL ? Color(red: 0.01, green: 0.14, blue: 0.08) : Color.white) : Palette.textSecondary)
                .frame(maxWidth: .infinity)
                .frame(height: 28)
                .background(isOn ? AnyShapeStyle(LinearGradient(colors: [theme.btnOnTop, theme.btnOnBottom], startPoint: .topLeading, endPoint: .bottomTrailing)) : AnyShapeStyle(Color.clear))
                .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                .contentShape(Rectangle())
        }
        .buttonStyle(PressScaleStyle(scale: 0.97))
        .help(title == "Full" ? "Full view: budgets, slots, all tabs & detail cards (380×700)" : "Compact view: balance, free margin, uPnL and open trades in a tight 380×430 layout")
    }

    private var modeSwitcher: some View {
        HStack(spacing: 4) {
            modeButton(m: .polymarket, title: "Polymarket", monogram: "A", statusColor: pmStatusColor)
            modeButton(m: .hyperliquid, title: "Hyperliquid", monogram: "H", statusColor: hlStatusColor)
        }
        .padding(4)
        .frame(maxWidth: .infinity)
        .background(Color.black.opacity(0.30), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(theme.accent.opacity(0.24), lineWidth: 0.8))
    }

    private func modeButton(m: WidgetMode, title: String, monogram: String, statusColor: Color) -> some View {
        let selected = vm.mode == m
        let t = m == .polymarket ? ThemeSpec.pm : ThemeSpec.hl
        let fg: Color = selected ? (m == .hyperliquid ? Color(red: 0.01, green: 0.13, blue: 0.08) : Color.white) : Palette.textSecondary
        return Button {
            withAnimation(.easeOut(duration: 0.18)) { vm.setMode(m) }
        } label: {
            HStack(spacing: 7) {
                ZStack {
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(selected ? Color.black.opacity(m == .hyperliquid ? 0.15 : 0.18) : t.accent.opacity(0.16))
                        .frame(width: 19, height: 19)
                    Text(monogram)
                        .font(.system(size: 10.5, weight: .heavy))
                        .foregroundStyle(selected ? fg : t.accent)
                }
                Text(title)
                    .font(.system(size: 10.5, weight: .bold))
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .foregroundStyle(fg)
                Circle().fill(statusColor).frame(width: 5.5, height: 5.5)
            }
            .frame(maxWidth: .infinity)
            .frame(height: 28)
            .background(
                Group {
                    if selected {
                        LinearGradient(colors: [t.btnOnTop, t.btnOnBottom], startPoint: .topLeading, endPoint: .bottomTrailing)
                    } else {
                        Color.clear
                    }
                }
            )
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            .shadow(color: selected ? t.accent.opacity(0.28) : Color.clear, radius: 6, y: 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(PressScaleStyle(scale: 0.98))
    }

    // MARK: Compact content (balance / margin / uPnL / trades)

    private var compactPmpnl: (Double, String) {
        let bets = vm.snap?.open_bets ?? []
        let liveBets = bets.filter { ($0.size_matched ?? 0) > 0 }
        if liveBets.isEmpty {
            return (vm.snap?.totals.realized_pnl ?? 0, "REALIZED")
        }
        let up = liveBets.reduce(0.0) { acc, b in
            let sh = b.size_matched ?? 0
            let bid = b.best_bid ?? b.price ?? 0
            let entry = b.price ?? 0
            return acc + (bid - entry) * sh
        }
        return (up, "OPEN uPnL")
    }

    @ViewBuilder
    private var compactContent: some View {
        VStack(spacing: 7) {
            compactHero
                .padding(.horizontal, 14)
            if let s = vm.hl, isHL, s.halted {
                haltBanner(s.halt_reason.isEmpty ? "HL risk halt" : s.halt_reason)
                    .padding(.horizontal, 14)
            } else if let s = vm.snap, !isHL, s.halted {
                haltBanner(s.halt_reason ?? "")
                    .padding(.horizontal, 14)
            }
            let note = isHL ? (!vm.hlWarning.isEmpty ? vm.hlWarning : vm.lastActionNote) : vm.lastActionNote
            if !note.isEmpty {
                Text(note)
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(theme.accent)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 14)
            }
            compactTradeList
                .padding(.horizontal, 14)
                .padding(.bottom, 10)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    private var compactHero: some View {
        VStack(spacing: 7) {
            if isHL {
                let p = vm.hl?.port
                let mockEq = p?.mock_equity ?? p?.testnet_usdc ?? 0
                let freeMock = p?.mock_free_usdc ?? p?.testnet_usdc ?? 0
                let up = p?.unrealized_pnl ?? 0
                HStack(spacing: 0) {
                    compactStat("BALANCE", String(format: "$%.2f", mockEq), Palette.textPrimary)
                    verticalDivider
                    compactStatUsdc("FREE", String(format: "$%.2f", freeMock), "Free mock USDC margin available")
                    verticalDivider
                    compactStat("uPnL", String(format: "%+.2f", up), up >= 0 ? theme.accent : Palette.danger)
                    verticalDivider
                    compactStat("AT RISK", String(format: "$%.2f", p?.open_risk_usd ?? 0), Palette.textPrimary)
                }
                Rectangle().fill(Palette.hairline).frame(height: 1)
                HStack(spacing: 6) {
                    Text("DD $\(String(format: "%.1f", p?.drawdown_usd ?? 0))/$\(String(format: "%.0f", p?.max_drawdown_usd ?? 60))")
                        .font(.system(size: 8.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.accent.opacity(0.9))
                    Spacer()
                    Text("\(p?.open_count ?? 0)/\(p?.max_open_positions ?? 8) slots · entry-bracket %")
                        .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                }
            } else {
                let upPair = compactPmpnl
                HStack(spacing: 0) {
                    compactStatUsdc("BAL", String(format: "$%.2f", vm.snap?.port.equity ?? 0), "Polymarket account equity (pUSD / USDC)")
                    verticalDivider
                    compactStatUsdc("CASH", String(format: "$%.2f", vm.snap?.port.cash_usd ?? 0), "Free USDC cash (available margin)")
                    verticalDivider
                    compactStat(upPair.1, String(format: "%+.2f", upPair.0), upPair.0 >= 0 ? Palette.live : Palette.danger)
                    verticalDivider
                    compactStat("EXPOS", String(format: "$%.2f", vm.snap?.port.open_exposure_total ?? 0), Palette.textPrimary)
                }
                Rectangle().fill(Palette.hairline).frame(height: 1)
                HStack(spacing: 6) {
                    Text("Bets today \(vm.snap?.order_budget.day_used ?? 0)/\(vm.snap?.order_budget.day_cap ?? 10)")
                        .font(.system(size: 8.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                    Spacer()
                    Text("Week \(vm.snap?.order_budget.week_used ?? 0)/\(vm.snap?.order_budget.week_cap ?? 40) · realized \(String(format: "%+.2f", vm.snap?.totals.realized_pnl ?? 0))")
                        .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                }
            }
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 8)
        .bentoSurface(radius: 13, tint: theme.accent)
    }

    private func compactStat(_ label: String, _ value: String, _ col: Color) -> some View {
        VStack(spacing: 2.5) {
            Text(label)
                .font(.system(size: 8, weight: .bold))
                .tracking(0.6)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
                .foregroundStyle(Palette.textSecondary)
            Text(value)
                .font(.system(size: 12.5, weight: .bold))
                .monospacedDigit()
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .foregroundStyle(col)
        }
        .frame(maxWidth: .infinity)
    }

    private func compactStatUsdc(_ label: String, _ value: String, _ tip: String) -> some View {
        VStack(spacing: 2.5) {
            HStack(spacing: 2) {
                Text(label)
                    .font(.system(size: 8, weight: .bold))
                    .tracking(0.5)
                    .foregroundStyle(Palette.textSecondary)
                CoinIcon(symbol: "USDC", size: 10, customTip: tip)
            }
            .frame(height: 10)
            Text(value)
                .font(.system(size: 12.5, weight: .bold))
                .monospacedDigit()
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .foregroundStyle(Palette.textPrimary)
        }
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private var compactTradeList: some View {
        if isHL {
            let positions = vm.hl?.positions ?? []
            let closed = vm.hl?.closed ?? []
            VStack(spacing: 5) {
                HStack(spacing: 5) {
                    MicroLabel("OPEN TRADES", color: Palette.textSecondary)
                    Text("\(positions.count)")
                        .font(.system(size: 9, weight: .heavy, design: .monospaced))
                        .foregroundStyle(theme.accent)
                    Spacer()
                    Text("SL / TP from entry")
                        .font(.system(size: 8.5, weight: .medium))
                        .foregroundStyle(Palette.textTertiary)
                }
                ScrollView(showsIndicators: false) {
                    VStack(spacing: 5) {
                        if positions.isEmpty {
                            HStack(spacing: 7) {
                                Image(systemName: "waveform.path.ecg").font(.system(size: 12)).foregroundStyle(theme.accent)
                                Text(vm.hl?.automation.running == true ? "No open perps — 7 mandates scanning" : "No open perps — click LIVE badge to start")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(Palette.textSecondary)
                                Spacer()
                            }
                            .padding(10)
                            .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
                        } else {
                            ForEach(positions) { p in hlCompactPosRow(p) }
                        }
                        if !closed.isEmpty {
                            HStack {
                                MicroLabel("CLOSED", color: Palette.textTertiary)
                                Spacer()
                                Text("\(vm.hl?.totals.closed_count ?? 0) settled")
                                    .font(.system(size: 8, weight: .medium, design: .monospaced))
                                    .foregroundStyle(Palette.textTertiary)
                            }
                            .padding(.top, 2)
                            ForEach(Array(closed.prefix(4))) { c in hlCompactClosedRow(c) }
                        }
                    }
                }
            }
        } else {
            let bets = vm.snap?.open_bets ?? []
            let recent = (vm.snap?.recent_orders ?? []).filter { $0.pnl != nil }
            VStack(spacing: 5) {
                HStack {
                    MicroLabel("OPEN BETS & BIDS", color: Palette.textSecondary)
                    Text("\(bets.count)")
                        .font(.system(size: 9, weight: .heavy, design: .monospaced))
                        .foregroundStyle(theme.accent)
                    Spacer()
                    Text("click \(statusLabel) to toggle bot")
                        .font(.system(size: 8, weight: .medium))
                        .foregroundStyle(Palette.textTertiary)
                }
                ScrollView(showsIndicators: false) {
                    VStack(spacing: 5) {
                        if bets.isEmpty {
                            HStack(spacing: 7) {
                                Image(systemName: "waveform.path").font(.system(size: 12)).foregroundStyle(theme.accent)
                                Text(vm.snap?.automation.running == true ? "No open bids — scanning for value" : "Bot stopped — click STOPPED badge to start")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(Palette.textSecondary)
                                Spacer()
                            }
                            .padding(10)
                            .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
                        } else {
                            ForEach(bets) { b in pmCompactBetRow(b) }
                        }
                        if !recent.isEmpty {
                            HStack {
                                MicroLabel("RECENT SETTLED", color: Palette.textTertiary)
                                Spacer()
                            }
                            .padding(.top, 2)
                            ForEach(Array(recent.prefix(4))) { r in pmCompactClosedRow(r) }
                        }
                    }
                }
            }
        }
    }

    private func hlCompactPosRow(_ p: HlPosition) -> some View {
        let long = p.side == "BUY"
        let sideColor = long ? theme.accent : Palette.danger
        let upCol = p.upnl >= 0 ? theme.accent : Palette.danger
        return HStack(spacing: 8) {
            CoinIcon(symbol: p.coin, size: 24)
            VStack(alignment: .leading, spacing: 2.5) {
                HStack(spacing: 4) {
                    Text(long ? "LONG" : "SHORT")
                        .font(.system(size: 8, weight: .heavy))
                        .foregroundStyle(sideColor)
                        .padding(.horizontal, 4)
                        .padding(.vertical, 1.5)
                        .background(sideColor.opacity(0.15), in: RoundedRectangle(cornerRadius: 3))
                    Text("\(Int(p.leverage))x")
                        .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                    if let tr = p.tranches {
                        Text("TASTE \(tr)/\(p.max_tranches ?? 3)")
                            .font(.system(size: 7.5, weight: .heavy))
                            .foregroundStyle(theme.accent)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 1)
                            .background(theme.accent.opacity(0.15), in: Capsule())
                    }
                    if !p.protected {
                        Image(systemName: "exclamationmark.shield.fill").font(.system(size: 9)).foregroundStyle(Palette.danger)
                    }
                }
                Text("\(fmtPrice(p.size)) @ \(fmtPrice(p.entry_price))")
                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textPrimary.opacity(0.92))
                    .lineLimit(1)
                HStack(spacing: 5) {
                    Image(systemName: p.protected ? "checkmark.shield.fill" : "shield.slash")
                        .font(.system(size: 7.5))
                        .foregroundStyle(p.protected ? theme.accent : Palette.danger)
                    Text("SL \(p.sl_price.map(fmtPrice) ?? "—") · TP \(p.tp_price.map(fmtPrice) ?? "—")")
                        .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 2)
            VStack(alignment: .trailing, spacing: 3) {
                Text(String(format: "%+.2f", p.upnl))
                    .font(.system(size: 13, weight: .bold))
                    .monospacedDigit()
                    .foregroundStyle(upCol)
                Text(String(format: "%+.2f%% ROE", p.roe_pct))
                    .font(.system(size: 8.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(upCol.opacity(0.88))
            }
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 7)
        .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
    }

    private func hlCompactClosedRow(_ c: HlClosed) -> some View {
        HStack(spacing: 6) {
            CoinIcon(symbol: c.coin, size: 17)
            Text(c.coin)
                .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                .foregroundStyle(Palette.textPrimary)
            Text(c.side == "BUY" ? "L" : "S")
                .font(.system(size: 8.5, weight: .heavy))
                .foregroundStyle(c.side == "BUY" ? theme.accent : Palette.danger)
            Spacer()
            Text(c.time)
                .font(.system(size: 8.5, design: .monospaced))
                .foregroundStyle(Palette.textTertiary)
            Text(String(format: "%+.2f", c.pnl))
                .font(.system(size: 10.5, weight: .bold))
                .monospacedDigit()
                .foregroundStyle(c.pnl >= 0 ? theme.accent : Palette.danger)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4.5)
        .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
    }

    private func pmCompactBetRow(_ b: BetRow) -> some View {
        let isLive = (b.size_matched ?? 0) > 0 || b.status == "FILLED"
        return HStack(spacing: 8) {
            LeagueBadge(league: b.league, size: 24)
            VStack(alignment: .leading, spacing: 3) {
                Text(b.question ?? "—")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(Palette.textPrimary)
                    .lineLimit(1)
                HStack(spacing: 5) {
                    Text("\(b.outcome ?? "") \(centsExact(b.price))")
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.accent)
                        .fixedSize()
                    Text("\((b.size_matched ?? 0).clean)/\((b.shares ?? 0).clean) sh")
                        .font(.system(size: 8.5, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                        .fixedSize()
                    if let fair = b.model_prob {
                        Text("FAIR \(centsExact(fair))")
                            .font(.system(size: 8, weight: .semibold, design: .monospaced))
                            .foregroundStyle(Palette.live)
                            .fixedSize()
                    }
                }
            }
            Spacer(minLength: 4)
            VStack(alignment: .trailing, spacing: 3) {
                Text(isLive ? "LIVE" : "BIDDING")
                    .font(.system(size: 8, weight: .heavy))
                    .foregroundStyle(isLive ? Palette.danger : Palette.bidding)
                Text("\(centsExact(b.price))→\(centsExact(b.best_bid))")
                    .font(.system(size: 9, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Palette.textPrimary)
                    .fixedSize()
                    .help("Entry bid → current market best bid")
            }
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 6)
        .bentoSurface(radius: 10, hoverable: false, tint: theme.accent)
    }

    private func pmCompactClosedRow(_ b: BetRow) -> some View {
        let pnl = b.pnl ?? 0
        return HStack(spacing: 6) {
            Circle().fill(pnl >= 0 ? Palette.live : Palette.danger).frame(width: 4, height: 4)
            Text(b.question ?? "—")
                .font(.system(size: 9.5, weight: .medium))
                .foregroundStyle(Palette.textSecondary)
                .lineLimit(1)
            Spacer(minLength: 6)
            Text(String(format: "%+.2f", pnl))
                .font(.system(size: 10.5, weight: .bold))
                .monospacedDigit()
                .foregroundStyle(pnl >= 0 ? Palette.live : Palette.danger)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4.5)
        .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
    }

    // MARK: Polymarket content

    @ViewBuilder
    private var pmContent: some View {
        heroSection
            .padding(.horizontal, 18)
            .padding(.bottom, 10)
        budgetGrid
            .padding(.horizontal, 18)
            .padding(.bottom, 10)
        if let s = vm.snap, s.halted {
            haltBanner(s.halt_reason ?? "")
                .padding(.horizontal, 18)
                .padding(.top, 8)
        }
        if !vm.lastActionNote.isEmpty {
            Text(vm.lastActionNote)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(theme.accent)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 18)
                .padding(.top, 6)
        }
        tabBar
            .padding(.horizontal, 18)
            .padding(.top, 10)
        content
            .padding(.horizontal, 18)
            .padding(.top, 10)
            .padding(.bottom, 14)
    }

    private var verticalDivider: some View {
        Rectangle().fill(Palette.hairline).frame(width: 1, height: 24)
    }

    private var heroSection: some View {
        VStack(spacing: 10) {
            HStack {
                HStack(spacing: 4) {
                    MicroLabel("LIVE EQUITY ·", color: Palette.textSecondary)
                    CoinIcon(symbol: "USDC", size: 14, customTip: "USDC (Polymarket pUSD)")
                }
                Spacer()
                let w = vm.snap?.wallet ?? ""
                Text(w.count > 12 ? String(w.prefix(6)) + "…" + String(w.suffix(4)) : w)
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Color.white.opacity(0.08), in: Capsule())
            }

            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(String(format: "$%.2f", vm.snap?.port.equity ?? 0))
                    .font(.system(size: 34, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(Palette.textPrimary)
                Spacer()
                let t = vm.snap?.totals ?? TotalsInfo(settled_count: 0, realized_pnl: 0, wins: 0, avg_clv: nil)
                VStack(alignment: .trailing, spacing: 5) {
                    MicroLabel("REALIZED", color: Palette.textSecondary)
                    Text(String(format: "%+.2f", t.realized_pnl))
                        .font(.system(size: 12.5, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(t.realized_pnl >= 0 ? Palette.live : Palette.danger)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background((t.realized_pnl >= 0 ? Palette.live : Palette.danger).opacity(0.13))
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
            }

            Rectangle().fill(Palette.hairline).frame(height: 1)

            HStack(spacing: 0) {
                statCellUsdc("CASH", String(format: "$%.2f", vm.snap?.port.cash_usd ?? 0), tooltip: "Free USDC cash")
                verticalDivider
                statCell("POSITIONS", String(format: "$%.2f", vm.snap?.port.positions_value ?? 0))
                verticalDivider
                statCell("EXPOSURE", String(format: "$%.2f", vm.snap?.port.open_exposure_total ?? 0))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .bentoSurface(radius: 16, tint: theme.accent)
    }

    private func statCell(_ label: String, _ value: String, color: Color = Palette.textPrimary) -> some View {
        VStack(spacing: 3) {
            MicroLabel(label, color: Palette.textSecondary)
            Text(value)
                .font(.system(size: 14.5, weight: .semibold))
                .monospacedDigit()
                .foregroundStyle(color)
        }
        .frame(maxWidth: .infinity)
    }

    private func statCellUsdc(_ prefix: String, _ value: String, tooltip: String, color: Color = Palette.textPrimary) -> some View {
        VStack(spacing: 3) {
            HStack(spacing: 3) {
                if !prefix.isEmpty {
                    Text(prefix)
                        .font(.system(size: 10, weight: .semibold))
                        .tracking(1.0)
                        .foregroundStyle(Palette.textSecondary)
                }
                CoinIcon(symbol: "USDC", size: 13, customTip: tooltip)
            }
            Text(value)
                .font(.system(size: 14.5, weight: .semibold))
                .monospacedDigit()
                .foregroundStyle(color)
        }
        .frame(maxWidth: .infinity)
    }

    private var budgetGrid: some View {
        let b = vm.snap?.order_budget ?? OrderBudget(day_used: 0, day_cap: 10, week_used: 0, week_cap: 40)
        return HStack(spacing: 10) {
            budgetCard("FILLS TODAY", resetHint: "07:00 ICT", used: b.day_used, cap: b.day_cap)
            budgetCard("THIS WEEK", resetHint: "MON 07:00", used: b.week_used, cap: b.week_cap)
        }
    }

    private func budgetCard(_ title: String, resetHint: String, used: Int, cap: Int) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            VStack(alignment: .leading, spacing: 2) {
                MicroLabel(title, color: Palette.textSecondary)
                Text("Resets " + resetHint)
                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
            }
            HStack(alignment: .firstTextBaseline, spacing: 2) {
                Text("\(used)")
                    .font(.system(size: 20, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(used >= cap ? Palette.danger : Palette.textPrimary)
                Text("/ \(cap)")
                    .font(.system(size: 12.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
                Spacer()
                Text(used >= cap ? "FULL" : "\(max(0, cap - used)) left")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(used >= cap ? Palette.danger : Palette.textSecondary)
            }
            HairlineProgress(used: used, cap: cap, accent: theme.accent)
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .bentoSurface(radius: 14, tint: theme.accent)
    }

    private func haltBanner(_ reason: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 11))
            Text("Risk halt: \(reason)")
                .font(.system(size: 10, weight: .medium))
                .lineLimit(2)
        }
        .foregroundStyle(Palette.danger)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(9)
        .background(Palette.danger.opacity(0.10))
        .clipShape(RoundedRectangle(cornerRadius: 8))
    }

    private var tabBar: some View {
        HStack(spacing: 4) {
            TabButtonView(title: "Open Bets", count: vm.snap?.open_bets.count, selected: tab == 0) {
                withAnimation(.easeOut(duration: 0.18)) { tab = 0 }
            }
            TabButtonView(title: "History", count: nil, selected: tab == 1) {
                withAnimation(.easeOut(duration: 0.18)) { tab = 1 }
            }
        }
        .padding(3)
        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Palette.hairline, lineWidth: 0.5))
    }

    @ViewBuilder
    private var content: some View {
        if tab == 0 { openBetsView } else { historyView }
    }

    private var openBetsView: some View {
        VStack(spacing: 11) {
            HStack(spacing: 10) {
                MicroLabel("POSITIONS & BIDS", color: Palette.textSecondary)
                Spacer()
                HStack(spacing: 4) {
                    Circle().fill(Palette.bidding).frame(width: 5, height: 5)
                    Text("Bidding")
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(Palette.textSecondary)
                }
                HStack(spacing: 4) {
                    Circle().fill(Palette.danger).frame(width: 5, height: 5)
                    Text("Live")
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(Palette.textSecondary)
                }
            }
            if let bets = vm.snap?.open_bets, !bets.isEmpty {
                ScrollView(showsIndicators: false) {
                    LazyVStack(spacing: 12) {
                        ForEach(bets) { b in OpenBetCardView(b: b) }
                    }
                }
            } else {
                emptyState(
                    symbol: "waveform.path",
                    title: "Scanning for value",
                    subtitle: "No open orders or positions right now.\nThe loop checks for qualifying bids every ~90s."
                )
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
    }

    private var historyView: some View {
        let t = vm.snap?.totals ?? TotalsInfo(settled_count: 0, realized_pnl: 0, wins: 0, avg_clv: nil)
        let winRate = t.settled_count > 0 ? Double(t.wins) / Double(t.settled_count) * 100 : 0
        return VStack(spacing: 10) {
            HStack {
                MicroLabel("PAST ORDERS", color: Palette.textSecondary)
                Spacer()
                if let rows = vm.snap?.recent_orders, !rows.isEmpty {
                    CapsuleTextButton(
                        title: "Dismiss all",
                        help: "Hide all expired/settled rows from this list — P&L totals are kept"
                    ) {
                        Task { await vm.dismissHistory() }
                    }
                }
            }

            HStack(spacing: 0) {
                miniMetric("SETTLED", "\(t.settled_count)")
                verticalDivider
                miniMetric("WIN RATE", String(format: "%.0f%%", winRate))
                verticalDivider
                miniMetric("AVG CLV", t.avg_clv.map { String(format: "%+.3f", $0) } ?? "—")
            }
            .padding(.vertical, 11)
            .bentoSurface(radius: 13, tint: theme.accent)

            if let rows = vm.snap?.recent_orders, !rows.isEmpty {
                ScrollView(showsIndicators: false) {
                    LazyVStack(spacing: 8) {
                        ForEach(rows) { b in historyCard(b) }
                    }
                }
            } else {
                emptyState(
                    symbol: "clock",
                    title: "No history yet",
                    subtitle: "Closed, expired, or settled live orders will appear here."
                )
            }
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private func miniMetric(_ label: String, _ value: String) -> some View {
        VStack(spacing: 3) {
            MicroLabel(label, color: Palette.textSecondary)
            Text(value)
                .font(.system(size: 14, weight: .semibold))
                .monospacedDigit()
                .foregroundStyle(Palette.textPrimary)
        }
        .frame(maxWidth: .infinity)
    }

    private func historyCard(_ b: BetRow) -> some View {
        let matched = b.size_matched ?? 0
        let filledTxt = matched > 0 ? "\(matched.clean)/\((b.shares ?? 0).clean) sh filled" : "0 sh filled"
        return HStack(alignment: .center, spacing: 10) {
            LeagueBadge(league: b.league, size: 38)
            VStack(alignment: .leading, spacing: 6) {
                Text(b.question ?? "—")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(Palette.textPrimary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 6) {
                    OutcomePill(outcome: b.outcome, price: b.price)
                    Text(filledTxt)
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                }
            }
            Spacer(minLength: 4)
            if let pnl = b.pnl {
                VStack(alignment: .trailing, spacing: 3) {
                    Text(String(format: "%+.2f", pnl))
                        .font(.system(size: 13, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(pnl >= 0 ? Palette.live : Palette.danger)
                    Text(b.note == "SOLD_EXIT" ? "SOLD" : "SETTLED")
                        .font(.system(size: 9, weight: .bold))
                        .tracking(0.8)
                        .foregroundStyle(b.note == "SOLD_EXIT" ? Palette.live : Palette.textSecondary)
                }
            } else {
                Text(b.status == "CANCELED" ? "EXPIRED" : (b.status ?? ""))
                    .font(.system(size: 9, weight: .bold))
                    .tracking(0.8)
                    .foregroundStyle(Palette.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 4)
                    .background(Color.white.opacity(0.09))
                    .clipShape(RoundedRectangle(cornerRadius: 5))
            }
            IconActionButton(
                icon: "xmark",
                tint: Palette.textSecondary,
                hoverTint: Palette.danger,
                hoverBg: Palette.danger.opacity(0.18),
                size: 24,
                help: "Dismiss this row from History (P&L totals kept)"
            ) {
                Task { await vm.dismissHistory(orderId: b.order_id) }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 13)
        .bentoSurface(radius: 13, tint: theme.accent)
    }

    private func emptyState(symbol: String, title: String, subtitle: String) -> some View {
        VStack(spacing: 10) {
            Spacer()
            Image(systemName: symbol)
                .font(.system(size: 22, weight: .light))
                .foregroundStyle(theme.accent)
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Palette.textPrimary)
            Text(subtitle)
                .font(.system(size: 10.5))
                .foregroundStyle(Palette.textSecondary)
                .multilineTextAlignment(.center)
                .lineSpacing(3)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    // MARK: - Hyperliquid content

    @ViewBuilder
    private var hlContent: some View {
        hlHero
            .padding(.horizontal, 18)
            .padding(.bottom, 7)
        hlMiniGrid
            .padding(.horizontal, 18)
            .padding(.bottom, 7)

        if let s = vm.hl, s.halted {
            haltBanner(s.halt_reason.isEmpty ? "HL risk halt" : s.halt_reason)
                .padding(.horizontal, 18)
                .padding(.top, 7)
        } else if let s = vm.hl, !s.automation.running, !s.positions.isEmpty {
            HStack(spacing: 7) {
                Image(systemName: "shield.lefthalf.filled").font(.system(size: 10.5))
                Text("Loop off — open position still protected by exchange SL/TP")
                    .font(.system(size: 9.5, weight: .semibold))
                    .lineLimit(1)
            }
            .foregroundStyle(Palette.warn)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(Palette.warn.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
            .padding(.horizontal, 18)
            .padding(.top, 7)
        }

        if !vm.lastActionNote.isEmpty || !vm.hlWarning.isEmpty {
            Text(!vm.hlWarning.isEmpty ? vm.hlWarning : vm.lastActionNote)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(!vm.hlWarning.isEmpty ? Palette.warn : theme.accent)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 18)
                .padding(.top, 5)
        }

        hlTabBar
            .padding(.horizontal, 18)
            .padding(.top, 7)
        hlTabContent
            .padding(.horizontal, 18)
            .padding(.top, 7)
            .padding(.bottom, 10)
    }

    private var hlHero: some View {
        let p = vm.hl?.port
        let mockEq = p?.mock_equity ?? p?.testnet_usdc ?? 0
        let sleeve = p?.sleeve_equity ?? p?.equity ?? 80
        let sleeveCap = p?.virtual_capital ?? 80
        let sleevePnl = sleeve - sleeveCap
        let up = p?.unrealized_pnl ?? 0
        let freeMock = p?.mock_free_usdc ?? p?.testnet_usdc ?? 0
        return VStack(spacing: 6) {
            HStack {
                MicroLabel("MOCK ACCOUNT EQUITY · TESTNET", color: theme.accent.opacity(0.95))
                Spacer()
                Text("NO REAL MONEY")
                    .font(.system(size: 8, weight: .heavy))
                    .tracking(0.5)
                    .foregroundStyle(Color(red: 0.01, green: 0.13, blue: 0.08))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2.5)
                    .background(theme.accent, in: Capsule())
            }

            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(String(format: "$%.2f", mockEq))
                        .font(.system(size: 30, weight: .semibold))
                        .monospacedDigit()
                        .lineLimit(1)
                        .foregroundStyle(Palette.textPrimary)
                    Text("of 1,000 mock USDC drip")
                        .font(.system(size: 9, weight: .medium))
                        .lineLimit(1)
                        .foregroundStyle(Palette.textTertiary)
                }
                Spacer(minLength: 4)
                VStack(alignment: .trailing, spacing: 3) {
                    Text("BOT $80 RISK SLEEVE")
                        .font(.system(size: 8.5, weight: .bold))
                        .tracking(0.4)
                        .foregroundStyle(Palette.textSecondary)
                    Text(String(format: "$%.2f", sleeve))
                        .font(.system(size: 16, weight: .bold))
                        .monospacedDigit()
                        .foregroundStyle(Palette.textPrimary)
                    Text(String(format: "%+.2f vs $%d budget", sleevePnl, Int(sleeveCap)))
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(sleevePnl >= 0 ? theme.accent : Palette.danger)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(theme.accent.opacity(0.08), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(theme.accent.opacity(0.20), lineWidth: 0.8))
            }

            Rectangle().fill(Palette.hairline).frame(height: 1)

            HStack(spacing: 0) {
                statCellUsdc("FREE", String(format: "$%.2f", freeMock), tooltip: "Free mock USDC available")
                verticalDivider
                statCell("uPnL", String(format: "%+.2f", up), color: up >= 0 ? theme.accent : Palette.danger)
                verticalDivider
                statCell("AT RISK", String(format: "$%.2f", p?.open_risk_usd ?? 0))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .bentoSurface(radius: 16, tint: theme.accent)
    }

    private var hlMiniGrid: some View {
        let p = vm.hl?.port
        let l = vm.hl?.limits
        let dayPnl = p?.daily_realized_pnl ?? 0
        let dayLim = p?.daily_loss_limit_usd ?? 4.0
        let openCnt = p?.open_count ?? 0
        let maxOpen = p?.max_open_positions ?? 2
        let maj = l?.cluster_open["l1_majors"] ?? 0
        let idio = l?.cluster_open["idiosyncratic"] ?? 0
        let levTxt = l.map { "\(Int($0.leverage))–\(Int($0.max_leverage))x" } ?? "5–10x"
        return HStack(spacing: 9) {
            VStack(alignment: .leading, spacing: 5) {
                MicroLabel(dayLim > 0 ? "DAILY LOSS GUARD" : "EXPOSURE MODE", color: Palette.textSecondary)
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text(String(format: "%+.2f", dayPnl))
                        .font(.system(size: 17, weight: .semibold))
                        .monospacedDigit()
                        .lineLimit(1)
                        .foregroundStyle(dayPnl < 0 ? Palette.danger : Palette.textPrimary)
                    Text(dayLim > 0 ? "/ -$\(String(format: "%.0f", dayLim))" : "no cap")
                        .font(.system(size: 10, weight: .medium))
                        .lineLimit(1)
                        .foregroundStyle(dayLim > 0 ? Palette.textSecondary : theme.accent.opacity(0.85))
                    Spacer(minLength: 0)
                }
                HStack(spacing: 7) {
                    HairlineProgress(used: 0, cap: 1, accent: theme.accent, fillFraction: min(1.0, (p?.drawdown_usd ?? 0) / max(1.0, p?.max_drawdown_usd ?? 60)))
                        .frame(width: 44)
                    Text(String(format: "DD $%.1f/$%.0f", p?.drawdown_usd ?? 0, p?.max_drawdown_usd ?? 60))
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.accent.opacity(0.85))
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .bentoSurface(radius: 14, tint: theme.accent)

            VStack(alignment: .leading, spacing: 5) {
                MicroLabel("SLOTS · \(levTxt)", color: Palette.textSecondary)
                HStack(alignment: .firstTextBaseline, spacing: 3) {
                    Text("\(openCnt)")
                        .font(.system(size: 18, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(Palette.textPrimary)
                    Text("/ \(maxOpen) open")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(Palette.textSecondary)
                    Spacer()
                }
                HStack(spacing: 7) {
                    HairlineProgress(used: openCnt, cap: maxOpen, accent: theme.accent)
                        .frame(width: 44)
                    Text((l?.cluster_max_positions ?? 1) >= 99 ? "per-pair rules" : "Maj \(maj) · Idio \(idio)")
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.accent.opacity(0.85))
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .bentoSurface(radius: 14, tint: theme.accent)
        }
    }

    private var hlTabBar: some View {
        HStack(spacing: 3) {
            TabButtonView(title: "Positions", count: vm.hl?.positions.count, selected: vm.hlTab == 0, accent: theme.accent, fontSize: 10) {
                withAnimation(.easeOut(duration: 0.16)) { vm.hlTab = 0 }
            }
            TabButtonView(title: "Markets", count: vm.hl?.watch.count, selected: vm.hlTab == 1, accent: theme.accent, fontSize: 10) {
                withAnimation(.easeOut(duration: 0.16)) { vm.hlTab = 1 }
            }
            TabButtonView(title: "Shadow", count: vm.hl?.shadow?.open_count, selected: vm.hlTab == 3, accent: theme.accent, fontSize: 10) {
                withAnimation(.easeOut(duration: 0.16)) { vm.hlTab = 3 }
            }
            TabButtonView(title: "Feed", count: nil, selected: vm.hlTab == 2, accent: theme.accent, fontSize: 10) {
                withAnimation(.easeOut(duration: 0.16)) { vm.hlTab = 2 }
            }
        }
        .padding(3)
        .background(Color.black.opacity(0.22), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(theme.accent.opacity(0.18), lineWidth: 0.6))
    }

    @ViewBuilder
    private var hlTabContent: some View {
        switch vm.hlTab {
        case 0: hlPositionsTab
        case 1: hlMarketsTab
        case 3: hlShadowTab
        default: hlFeedTab
        }
    }

    private var hlPositionsTab: some View {
        ScrollView(showsIndicators: false) {
            VStack(spacing: 9) {
                HStack {
                    MicroLabel("OPEN PERPS", color: Palette.textSecondary)
                    Spacer()
                    Text("\(vm.hl?.watch.count ?? 7) mandates · locked TP")
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                }
                if let positions = vm.hl?.positions, !positions.isEmpty {
                    ForEach(positions) { pos in hlPositionCard(pos) }
                } else {
                    hlEmptyBox(
                        symbol: "waveform.path.ecg",
                        title: "No open positions",
                        subtitle: "7 per-pair mandates (incl. Taste & Scale) · 1 per coin.\nExchange SL + locked maker TP placed on every fill."
                    )
                }

                if let closed = vm.hl?.closed, !closed.isEmpty {
                    HStack {
                        MicroLabel("RECENT CLOSED", color: Palette.textSecondary)
                        Spacer()
                        Text("\(vm.hl?.totals.closed_count ?? 0) settled")
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(Palette.textTertiary)
                    }
                    .padding(.top, 4)
                    ForEach(Array(closed.prefix(6))) { c in hlClosedRow(c) }
                }
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private func hlPositionCard(_ p: HlPosition) -> some View {
        let long = p.side == "BUY"
        let sideColor = long ? theme.accent : Palette.danger
        let upCol = p.upnl >= 0 ? theme.accent : Palette.danger
        return VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        CoinIcon(symbol: p.coin, size: 26)
                        Text(long ? "LONG" : "SHORT")
                            .font(.system(size: 9, weight: .heavy))
                            .foregroundStyle(sideColor)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 2)
                            .background(sideColor.opacity(0.14), in: RoundedRectangle(cornerRadius: 4))
                        Text("\(Int(p.leverage))x ISO")
                            .font(.system(size: 9, weight: .bold, design: .monospaced))
                            .foregroundStyle(Palette.textSecondary)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 2)
                            .background(Color.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 4))
                        if let tr = p.tranches {
                            Text("TASTE \(tr)/\(p.max_tranches ?? 3)")
                                .font(.system(size: 8.5, weight: .heavy))
                                .foregroundStyle(theme.accent)
                                .padding(.horizontal, 5)
                                .padding(.vertical, 2)
                                .background(theme.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 4))
                                .help("Taste & Scale: small starter position that adds tranches as price moves in its favor and ratchets SL to lock profit")
                        }
                    }
                    Text("\(fmtPrice(p.size)) · $\(String(format: "%.2f", p.notional)) notional")
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                }

                Spacer(minLength: 4)

                VStack(alignment: .trailing, spacing: 2) {
                    Text(String(format: "%+.2f", p.upnl))
                        .font(.system(size: 15, weight: .bold))
                        .monospacedDigit()
                        .foregroundStyle(upCol)
                    Text(String(format: "%+.2f%% ROE", p.roe_pct))
                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(upCol.opacity(0.85))
                }
            }

            HStack {
                Text("Entry \(fmtPrice(p.entry_price)) → Mark \(fmtPrice(p.mark_price))")
                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textPrimary.opacity(0.9))
                Spacer()
                if let age = p.age_min {
                    Text(age >= 60 ? String(format: "%dh%dm", Int(age) / 60, Int(age) % 60) : "\(Int(age))m")
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                }
            }

            HStack {
                Text(p.strategy ?? "Mandate")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(theme.accent.opacity(0.9))
                Spacer()
                Text("Bracket % measured from entry")
                    .font(.system(size: 8.5, weight: .medium))
                    .foregroundStyle(Palette.textTertiary)
            }
            HStack(spacing: 6) {
                bracketBox("STOP", p.sl_price.map(fmtPrice) ?? "—", p.sl_pct.map { String(format: "%.2f%%", $0) }, Palette.danger)
                bracketBox("TARGET", p.tp_price.map(fmtPrice) ?? "—", String(format: "+%.2f%%", p.tp_pct ?? 0) as String?, theme.accent)
                bracketBox("LIQ", p.liq_px.map(fmtPrice) ?? "—", String(format: "%.1f%%", p.liq_pct ?? -(p.liq_dist_pct ?? 0)) as String?, Palette.textSecondary)
            }

            HStack(spacing: 6) {
                Image(systemName: p.protected ? "checkmark.shield.fill" : "exclamationmark.shield.fill")
                    .font(.system(size: 10))
                    .foregroundStyle(p.protected ? theme.accent : Palette.danger)
                Text(p.protected ? ((p.tp_locked ?? false) ? "TP LOCKED (maker) · SL/TP on exchange" : "Exchange SL/TP active") : "PROTECTION MISSING — retrying")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(p.protected ? theme.accent : Palette.danger)
                Spacer()
                Text(String(format: "Risk $%.2f", p.risk_usd))
                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
            }
        }
        .padding(12)
        .bentoSurface(radius: 13, tint: theme.accent)
    }

    private func bracketBox(_ title: String, _ value: String, _ sub: String?, _ col: Color) -> some View {
        VStack(spacing: 2) {
            Text(title)
                .font(.system(size: 8.5, weight: .bold))
                .tracking(0.7)
                .foregroundStyle(col.opacity(0.9))
            Text(value)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .foregroundStyle(Palette.textPrimary)
            if let sub {
                Text(sub)
                    .font(.system(size: 8.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 6)
        .background(col.opacity(0.08), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
    }

    private func hlClosedRow(_ c: HlClosed) -> some View {
        HStack(spacing: 8) {
            CoinIcon(symbol: c.coin, size: 22)
                .frame(width: 28, alignment: .leading)
            Text(c.side == "BUY" ? "LONG" : "SHORT")
                .font(.system(size: 9, weight: .heavy))
                .foregroundStyle(c.side == "BUY" ? theme.accent : Palette.danger)
            Text("\(fmtPrice(c.entry_price)) → \(c.exit_price.map(fmtPrice) ?? "—")")
                .font(.system(size: 9.5, design: .monospaced))
                .foregroundStyle(Palette.textSecondary)
            Spacer()
            VStack(alignment: .trailing, spacing: 1) {
                Text(String(format: "%+.2f", c.pnl))
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .foregroundStyle(c.pnl >= 0 ? theme.accent : Palette.danger)
                Text(c.time)
                    .font(.system(size: 8.5, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
            }
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 9)
        .bentoSurface(radius: 11, tint: theme.accent)
    }

    private var hlMarketsTab: some View {
        let cols = [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)]
        return ScrollView(showsIndicators: false) {
            VStack(spacing: 7) {
                HStack {
                    MicroLabel("PER-PAIR MANDATES · LIVE", color: Palette.textSecondary)
                    Spacer()
                    Text("own tf · SL · TP")
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(theme.accent.opacity(0.85))
                }
                LazyVGrid(columns: cols, spacing: 7) {
                    ForEach(vm.hl?.watch ?? []) { w in hlWatchCard(w) }
                }
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "square.stack.3d.up.fill")
                        .font(.system(size: 10))
                        .foregroundStyle(theme.accent.opacity(0.8))
                    Text("Each pair trades its own pre-OOS strategy/direction/SL/TP.\n1 live position per coin (HL nets per coin) · daily guard off · $60 backstop.")
                        .font(.system(size: 9, weight: .medium))
                        .foregroundStyle(Palette.textSecondary)
                        .lineSpacing(2)
                    Spacer(minLength: 0)
                }
                .padding(9)
                .bentoSurface(radius: 11, hoverable: false, tint: theme.accent)
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private func hlWatchCard(_ w: HlWatch) -> some View {
        let chg = w.chg_pct ?? 0
        let sparkCol = chg >= 0 ? theme.accent : Palette.danger
        let stateCol: Color = {
            switch w.state {
            case "OPEN": return theme.accent
            case "SCANNING": return Palette.textSecondary
            case "COOLDOWN": return Palette.warn
            case "ORDER": return Palette.warn
            default: return Palette.textTertiary
            }
        }()
        let stateText = w.state == "COOLDOWN" ? "CD \(max(1, Int(ceil(Double(w.cooldown_sec) / 60.0))))m" : w.state
        return VStack(alignment: .leading, spacing: 3.5) {
            HStack(spacing: 5) {
                CoinIcon(symbol: w.coin, size: 24)
                Text("\(Int(w.mandate_lev ?? Double(w.max_lev)))x ISO")
                    .font(.system(size: 8.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
                Spacer()
                Circle().fill(stateCol).frame(width: 5, height: 5)
                Text(stateText)
                    .font(.system(size: 7.5, weight: .bold))
                    .tracking(0.2)
                    .foregroundStyle(stateCol)
            }
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text("$" + fmtPrice(w.price))
                    .font(.system(size: 12.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Palette.textPrimary)
                Spacer()
                Text(String(format: "%+.2f%%", chg))
                    .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(sparkCol)
            }
            SparklineView(values: w.spark, color: sparkCol)
                .frame(height: 11)
            Text(w.strategy ?? "Mandate")
                .font(.system(size: 8.5, weight: .bold))
                .foregroundStyle(theme.accent.opacity(0.95))
                .lineLimit(1)
            Text(w.mandate_desc ?? "")
                .font(.system(size: 7.8, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.textSecondary)
                .lineLimit(1)
            HStack(spacing: 4) {
                Text(w.entry_mode == "maker" ? "maker entry" : "taker entry")
                    .font(.system(size: 8, weight: .semibold))
                    .foregroundStyle(Palette.textTertiary)
                Spacer()
                Text("TP locked")
                    .font(.system(size: 8, weight: .bold))
                    .foregroundStyle(theme.accent.opacity(0.8))
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 4.5)
        .bentoSurface(radius: 12, tint: w.state == "OPEN" ? theme.accent : nil)
    }


    private var hlShadowTab: some View {
        let sh = vm.hl?.shadow
        let totR = sh?.realized_pnl ?? 0
        let totU = sh?.upnl_total ?? 0
        return ScrollView(showsIndicators: false) {
            VStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        MicroLabel("MAINNET SHADOW LAB", color: Palette.textSecondary)
                        Spacer()
                        Text(sh?.note ?? "Mainnet books · $0 real")
                            .font(.system(size: 8.5, weight: .medium))
                            .foregroundStyle(theme.accent.opacity(0.85))
                    }
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(String(format: "%+.3f", totR + totU))
                            .font(.system(size: 20, weight: .bold))
                            .monospacedDigit()
                            .foregroundStyle((totR + totU) >= 0 ? theme.accent : Palette.danger)
                        Text(String(format: "Real %+.3f", totR))
                            .font(.system(size: 10, weight: .medium, design: .monospaced))
                            .foregroundStyle(Palette.textSecondary)
                        Spacer()
                        Text("\(sh?.open_count ?? 0) open · \(sh?.pending_count ?? 0) orders · \(sh?.closed_count ?? 0) closed")
                            .font(.system(size: 8.5, weight: .medium))
                            .foregroundStyle(Palette.textTertiary)
                    }
                }
                .padding(11)
                .bentoSurface(radius: 13, tint: theme.accent)

                ForEach(sh?.sleeves ?? []) { sl in hlShadowSleeveCard(sl) }
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private func hlShadowSleeveCard(_ sl: HlShadowSleeve) -> some View {
        let r = sl.realized_pnl ?? 0
        let u = sl.upnl ?? 0
        let style = (sl.style ?? "trend").uppercased()
        let net = r + u
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(style)
                    .font(.system(size: 8, weight: .heavy, design: .monospaced))
                    .foregroundStyle(theme.accent)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 2)
                    .background(theme.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 4))
                Text(sl.label ?? sl.id)
                    .font(.system(size: 11.5, weight: .bold))
                    .foregroundStyle(Palette.textPrimary)
                Spacer()
                Text(String(format: "%+.3f", net))
                    .font(.system(size: 13, weight: .bold, design: .monospaced))
                    .foregroundStyle(net >= 0 ? theme.accent : Palette.danger)
            }
            HStack {
                Text("Real $\(String(format: "%+.3f", r)) · U $\(String(format: "%+.3f", u))")
                    .font(.system(size: 9, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
                Spacer()
                Text("\(sl.open_count ?? 0) open · \(sl.pending_count ?? 0) pend · \(sl.closed_count ?? 0) closed")
                    .font(.system(size: 8.5, weight: .medium))
                    .foregroundStyle(Palette.textTertiary)
            }
            if let best = sl.best_spread_apr {
                Text(String(format: "Best funding spread now %.1f%% APR · enters ≥ %.0f%% APR", best, sl.min_apr_pct ?? 50))
                    .font(.system(size: 8.8, weight: .semibold, design: .monospaced))
                    .foregroundStyle(best >= (sl.min_apr_pct ?? 50) ? theme.accent : Palette.textTertiary)
            }
            if let pos = sl.positions, !pos.isEmpty {
                ForEach(pos) { p in hlShadowPosRow(p) }
            } else if (sl.open_count ?? 0) == 0 {
                Text(style == "CARRY" ? "Waiting for cross-venue funding dislocation ≥ threshold." : "Scanning closed mainnet bars for next signal...")
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(Palette.textTertiary)
            }
        }
        .padding(10)
        .bentoSurface(radius: 12, tint: theme.accent)
    }

    private func hlShadowPosRow(_ p: HlShadowPos) -> some View {
        let up = p.upnl ?? 0
        let col = up >= 0 ? theme.accent : Palette.danger
        return VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 5) {
                CoinIcon(symbol: p.coin ?? "", size: 20)
                if p.kind == "carry" {
                    Text("HL \(p.hl_leg ?? "?") / BN \(p.bn_leg ?? "?")")
                        .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(theme.accent)
                    Spacer()
                    Text(String(format: "%.1f%% APR", p.apr_pct ?? 0))
                        .font(.system(size: 8.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.textSecondary)
                    Text(String(format: "%+.3f", up))
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(col)
                } else {
                    Text((p.side ?? "") == "BUY" ? "LONG" : "SHORT")
                        .font(.system(size: 8, weight: .heavy))
                        .foregroundStyle((p.side ?? "") == "BUY" ? theme.accent : Palette.danger)
                    Text("\(Int(p.leverage ?? 1))x")
                        .font(.system(size: 8, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.textTertiary)
                    Spacer()
                    Text(String(format: "%+.3f", up))
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(col)
                }
            }
            if p.kind == "carry" {
                Text(String(format: "funding collected $%+.4f · held %.1fh", p.funding ?? 0, (p.age_min ?? 0) / 60.0))
                    .font(.system(size: 8.2, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
            } else {
                Text("entry \(fmtPrice(p.entry_price ?? 0)) → \(fmtPrice(p.mark_price ?? 0)) · SL \(fmtPrice(p.sl_price ?? 0)) · TP \(fmtPrice(p.tp_price ?? 0))")
                    .font(.system(size: 8.2, design: .monospaced))
                    .foregroundStyle(Palette.textSecondary)
            }
        }
        .padding(7)
        .background(Color.black.opacity(0.16), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
    }

    private var hlFeedTab: some View {
        ScrollView(showsIndicators: false) {
            VStack(spacing: 7) {
                HStack {
                    MicroLabel("BOT EVENTS & SIGNALS", color: Palette.textSecondary)
                    Spacer()
                    Text("live from bot log")
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(theme.accent.opacity(0.8))
                }
                if let feed = vm.hl?.feed, !feed.isEmpty {
                    ForEach(feed) { item in hlFeedRow(item) }
                } else {
                    hlEmptyBox(symbol: "bolt.horizontal.circle", title: "No HL events yet", subtitle: "Entries, exits, SL/TP protection, and errors appear here.")
                }
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private func hlFeedRow(_ item: HlFeedItem) -> some View {
        let col: Color = {
            switch item.tone {
            case "good": return theme.accent
            case "bad": return Palette.danger
            case "warn": return Palette.warn
            case "accent": return theme.accentBright
            default: return Palette.textSecondary
            }
        }()
        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text(item.time)
                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.textTertiary)
                Text(item.label)
                    .font(.system(size: 8.5, weight: .heavy))
                    .tracking(0.5)
                    .foregroundStyle(col)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(col.opacity(0.14), in: RoundedRectangle(cornerRadius: 4))
                if item.coin != "HL" {
                    CoinIcon(symbol: item.coin, size: 18)
                }
                Spacer()
            }
            Text(item.text)
                .font(.system(size: 10, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.textSecondary)
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 9)
        .bentoSurface(radius: 11, tint: theme.accent)
    }

    private func hlEmptyBox(symbol: String, title: String, subtitle: String) -> some View {
        VStack(spacing: 7) {
            Image(systemName: symbol)
                .font(.system(size: 20, weight: .light))
                .foregroundStyle(theme.accent)
            Text(title)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(Palette.textPrimary)
            Text(subtitle)
                .font(.system(size: 10))
                .foregroundStyle(Palette.textSecondary)
                .multilineTextAlignment(.center)
                .lineSpacing(2)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 20)
        .padding(.horizontal, 12)
        .bentoSurface(radius: 13, hoverable: false, tint: theme.accent)
    }
}

// MARK: - Keychain Settings window

struct KeyStatusInfo: Codable {
    let present: Bool
    let source: String?
    let public_info: String?
    let label: String
    let group: String
}

struct KeyStatusResponse: Codable {
    let available: Bool
    let keys: [String: KeyStatusInfo]
}

struct KeyFieldSpec: Identifiable {
    let id: String
    let group: String
    let label: String
    let secret: Bool
    let tip: String
}

let keyFieldSpecs: [KeyFieldSpec] = [
    KeyFieldSpec(id: "PM_SESSION_PRIVATE_KEY", group: "Polymarket", label: "CLOB Session Private Key", secret: true, tip: "CLOB-only trading key (no withdrawals). Master EOA key is NEVER accepted here."),
    KeyFieldSpec(id: "PM_DEPOSIT_WALLET_ADDRESS", group: "Polymarket", label: "Deposit Wallet Address", secret: false, tip: "Public Deposit Wallet address paired with the session key."),
    KeyFieldSpec(id: "HL_AGENT_PRIVATE_KEY", group: "Hyperliquid", label: "Agent / API Private Key", secret: true, tip: "Used for testnet orders only when data/hl_testnet_agent.json is absent. Loop refuses mainnet URLs."),
    KeyFieldSpec(id: "HL_MASTER_ADDRESS", group: "Hyperliquid", label: "Master Public Address", secret: false, tip: "Public wallet address used for account queries."),
    KeyFieldSpec(id: "DYDX_PRIVATE_KEY", group: "dYdX Chain", label: "Wallet Private Key (hex)", secret: true, tip: "Stored in Keychain for future live opt-in. Paper sleeves need no key."),
    KeyFieldSpec(id: "ASTER_API_KEY", group: "Aster", label: "API Key", secret: true, tip: "Stored in Keychain for future live opt-in. Paper sleeves need no key."),
    KeyFieldSpec(id: "ASTER_API_SECRET", group: "Aster", label: "API Secret", secret: true, tip: "Stored in Keychain for future live opt-in. Paper sleeves need no key."),
    KeyFieldSpec(id: "LIGHTER_API_PRIVATE_KEY", group: "Lighter", label: "API Private Key", secret: true, tip: "Stored in Keychain for future live opt-in. Paper sleeves need no key."),
]

enum KeychainBridge {
    private static func runSecurity(_ args: [String], stdin: String? = nil) -> (Bool, String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/security")
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        let inputPipe = stdin != nil ? Pipe() : nil
        if let inputPipe { p.standardInput = inputPipe }
        do {
            try p.run()
            if let inputPipe, let stdin {
                if let data = stdin.data(using: .utf8) {
                    try? inputPipe.fileHandleForWriting.write(contentsOf: data)
                }
                try? inputPipe.fileHandleForWriting.close()
            }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            let text = String(data: data, encoding: .utf8) ?? ""
            return (p.terminationStatus == 0, text.trimmingCharacters(in: .whitespacesAndNewlines))
        } catch {
            return (false, error.localizedDescription)
        }
    }

    static func save(key: String, value: String) async -> (Bool, String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !trimmed.contains("\n"), !trimmed.contains("\r") else {
            return (false, "Value is empty")
        }
        return await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                _ = runSecurity(["delete-generic-password", "-s", "com.autotrader.keys", "-a", key])
                let (ok, msg) = runSecurity(
                    ["add-generic-password", "-s", "com.autotrader.keys", "-a", key, "-T", "/usr/bin/security", "-w"],
                    stdin: "\(trimmed)\n\(trimmed)\n"
                )
                guard ok else {
                    cont.resume(returning: (false, "Keychain write failed: \(msg.prefix(80))"))
                    return
                }
                let (readOk, readBack) = runSecurity(["find-generic-password", "-s", "com.autotrader.keys", "-a", key, "-w"])
                let verified = readOk && readBack == trimmed
                cont.resume(returning: (verified, verified ? "Saved to macOS Keychain" : "Keychain write verification failed"))
            }
        }
    }

    static func delete(key: String) async -> Bool {
        await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                let (ok, _) = runSecurity(["delete-generic-password", "-s", "com.autotrader.keys", "-a", key])
                cont.resume(returning: ok)
            }
        }
    }
}

@MainActor
final class SettingsViewModel: ObservableObject {
    @Published var status: KeyStatusResponse?
    @Published var fields: [String: String] = [:]
    @Published var notes: [String: String] = [:]
    @Published var busyKey: String?

    func refresh() async {
        status = await runBackend(args: ["key-status"], as: KeyStatusResponse.self)
    }

    func save(_ key: String) {
        guard let val = fields[key], !val.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            notes[key] = "Type a value first"
            return
        }
        busyKey = key
        Task {
            let (ok, msg) = await KeychainBridge.save(key: key, value: val)
            fields[key] = ""
            notes[key] = msg
            busyKey = nil
            await refresh()
            if !ok { return }
            Task {
                try? await Task.sleep(nanoseconds: 4_000_000_000)
                if notes[key] == "Saved to macOS Keychain" { notes[key] = nil }
            }
        }
    }

    func clear(_ key: String) {
        busyKey = key
        Task {
            let ok = await KeychainBridge.delete(key: key)
            notes[key] = ok ? "Removed from Keychain" : "No Keychain item removed"
            busyKey = nil
            await refresh()
        }
    }
}

struct SettingsView: View {
    @StateObject private var model = SettingsViewModel()
    private let groups = ["Polymarket", "Hyperliquid", "dYdX Chain", "Aster", "Lighter"]

    var body: some View {
        ZStack {
            LinearGradient(
                colors: [Color(red: 0.09, green: 0.07, blue: 0.09), Color(red: 0.05, green: 0.08, blue: 0.07)],
                startPoint: .topLeading, endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            VStack(spacing: 12) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("KEYS & SETUP")
                            .font(.system(size: 14, weight: .heavy))
                            .tracking(1.2)
                            .foregroundStyle(Palette.textPrimary)
                        Text("Stored encrypted in macOS Keychain (com.autotrader.keys). Secrets are never read back into this UI.")
                            .font(.system(size: 10.5))
                            .foregroundStyle(Palette.textSecondary)
                    }
                    Spacer()
                    Button { SettingsWindowController.shared.close() } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 18))
                            .foregroundStyle(Palette.textSecondary)
                    }
                    .buttonStyle(.plain)
                }

                HStack(spacing: 8) {
                    Image(systemName: "lock.shield.fill").foregroundStyle(Palette.live)
                    Text("Master EOA private keys are NEVER accepted. For Polymarket use a CLOB-scoped session key.")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(Palette.textPrimary)
                    Spacer()
                }
                .padding(9)
                .background(Palette.live.opacity(0.10), in: RoundedRectangle(cornerRadius: 9))

                ScrollView(showsIndicators: false) {
                    VStack(spacing: 12) {
                        ForEach(groups, id: \.self) { group in
                            VStack(alignment: .leading, spacing: 8) {
                                Text(group.uppercased())
                                    .font(.system(size: 10, weight: .heavy))
                                    .tracking(1.1)
                                    .foregroundStyle(Palette.accent)
                                ForEach(keyFieldSpecs.filter { $0.group == group }) { spec in
                                    fieldRow(spec)
                                }
                            }
                            .padding(11)
                            .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 11))
                        }
                    }
                    .padding(.bottom, 4)
                }

                HStack {
                    Text("dYdX, Aster and Lighter sleeves currently run in paper mode and need no keys.")
                        .font(.system(size: 10))
                        .foregroundStyle(Palette.textTertiary)
                    Spacer()
                    Button("Refresh") { Task { await model.refresh() } }
                        .buttonStyle(.bordered)
                        .tint(.gray)
                }
            }
            .padding(16)
        }
        .frame(width: 500, height: 660)
        .task { await model.refresh() }
    }

    private func fieldRow(_ spec: KeyFieldSpec) -> some View {
        let st = model.status?.keys[spec.id]
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Text(spec.label).font(.system(size: 11.5, weight: .semibold)).foregroundStyle(Palette.textPrimary)
                Spacer()
                if let st, st.present {
                    Text(sourceBadge(st.source) + (st.public_info.map { " · " + shortAddr($0) } ?? ""))
                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.live)
                } else {
                    Text("not set").font(.system(size: 9.5)).foregroundStyle(Palette.textTertiary)
                }
            }
            HStack(spacing: 6) {
                Group {
                    if spec.secret {
                        SecureField("Enter to save in Keychain…", text: bindingFor(spec.id))
                    } else {
                        TextField("Enter public address / value…", text: bindingFor(spec.id))
                    }
                }
                .textFieldStyle(.plain)
                .font(.system(size: 11, design: .monospaced))
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
                .background(Color.black.opacity(0.35), in: RoundedRectangle(cornerRadius: 7))
                .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.white.opacity(0.12)))

                Button(model.busyKey == spec.id ? "…" : "Save") { model.save(spec.id) }
                    .buttonStyle(.borderedProminent)
                    .tint(Palette.accent)
                    .disabled(model.busyKey != nil)

                if st?.source == "keychain" {
                    Button("Clear") { model.clear(spec.id) }
                        .buttonStyle(.bordered)
                        .disabled(model.busyKey != nil)
                }
            }
            Text(model.notes[spec.id] ?? spec.tip)
                .font(.system(size: 9.5))
                .foregroundStyle(model.notes[spec.id] != nil ? Palette.accent : Palette.textTertiary)
                .lineLimit(2)
        }
        .help(spec.tip)
    }

    private func bindingFor(_ key: String) -> Binding<String> {
        Binding(get: { model.fields[key] ?? "" }, set: { model.fields[key] = $0 })
    }

    private func sourceBadge(_ src: String?) -> String {
        switch src {
        case "keychain": return "● KEYCHAIN"
        case "env": return "● .env"
        case "file": return "● agent file"
        default: return "● active"
        }
    }

    private func shortAddr(_ s: String) -> String {
        guard s.count > 16 else { return s }
        return String(s.prefix(8)) + "…" + String(s.suffix(4))
    }
}

final class SettingsWindowController: NSObject, NSWindowDelegate {
    static let shared = SettingsWindowController()
    private var window: NSWindow?

    func show() {
        if let w = window {
            NSApp.setActivationPolicy(.regular)
            w.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 500, height: 660),
            styleMask: [.titled, .closable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        win.title = "AutoTrader Settings"
        win.titlebarAppearsTransparent = true
        win.isReleasedWhenClosed = false
        win.delegate = self
        win.contentViewController = NSHostingController(rootView: SettingsView())
        win.setContentSize(NSSize(width: 500, height: 660))
        win.center()
        window = win
        NSApp.setActivationPolicy(.regular)
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func close() {
        window?.close()
    }

    func windowWillClose(_ notification: Notification) {
        window = nil
        NSApp.setActivationPolicy(.accessory)
    }
}

// MARK: - App entry

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@main
struct AutoTraderWidgetApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    var body: some Scene {
        WindowGroup {
            AutoTraderWidgetView()
        }
        .windowStyle(.hiddenTitleBar)
        .windowResizability(.automatic)
        .commands { CommandGroup(replacing: .newItem) {} }
    }
}
