"""Base interface and pure normalization helpers for perp venue adapters."""
import time

import requests


def assert_paper_only(cfg):
    mode = (cfg or {}).get("execution_mode", "paper")
    if mode != "paper":
        raise PermissionError(
            f"Live order placement is disabled in this build (execution_mode={mode!r}). Only 'paper' is supported."
        )


def normalize_candles(rows, tf_min, now_ms=None, limit=300):
    """Normalize raw tuples (open_time_ms, o, h, l, c, v) into a tf dict of CLOSED bars only."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    span_ms = int(tf_min) * 60_000
    seen = {}
    for t, o, h, l, c, v in rows:
        t = int(t)
        if t + span_ms > now_ms:
            continue
        seen[t] = (t, float(o), float(h), float(l), float(c), float(v))
    ordered = [seen[k] for k in sorted(seen)]
    if limit and len(ordered) > limit:
        ordered = ordered[-limit:]
    return {
        "t": [r[0] for r in ordered],
        "o": [r[1] for r in ordered],
        "h": [r[2] for r in ordered],
        "l": [r[3] for r in ordered],
        "c": [r[4] for r in ordered],
        "v": [r[5] for r in ordered],
        "close_t": [r[0] + span_ms for r in ordered],
    }


class VenueAdapter:
    """Read-only public market data interface for a perpetual DEX."""

    venue_id = "base"
    display_name = "Base"
    base_url = ""
    supports_testnet = False

    def __init__(self, timeout=10.0):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "autotrader-mac-widget/0.2 (+https://github.com/eggy-e4e/auto-trader)"})
        self._markets_cache = None
        self._markets_ts = 0.0

    def default_coins(self):
        return ["BTC", "ETH", "SOL"]

    def symbol_for(self, coin):
        return coin

    def coin_for_symbol(self, symbol):
        return symbol

    def markets_map(self):
        """Return {COIN_TICKER: venue_symbol} cached for 10 minutes."""
        if self._markets_cache is None or time.time() - self._markets_ts > 600:
            self._markets_cache = self._fetch_markets_map()
            self._markets_ts = time.time()
        return self._markets_cache

    def _fetch_markets_map(self):
        return {c: self.symbol_for(c) for c in self.default_coins()}

    def _get_json(self, path_or_url, params=None):
        url = path_or_url if path_or_url.startswith("http") else self.base_url.rstrip("/") + path_or_url
        r = self.session.get(url, params=params, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def candles(self, coin, tf_min, limit=300):
        raise NotImplementedError

    def mids(self):
        raise NotImplementedError

    def quote(self, coin):
        m = self.mids().get(coin)
        return {"bid": m or 0.0, "ask": m or 0.0, "last": m or 0.0}
