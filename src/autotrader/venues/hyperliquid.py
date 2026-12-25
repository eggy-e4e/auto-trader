"""Hyperliquid public mainnet market-data adapter (read-only info endpoint only)."""
import time

import requests

from .base import VenueAdapter, normalize_candles


class HyperliquidAdapter(VenueAdapter):
    venue_id = "hyperliquid"
    display_name = "Hyperliquid"
    base_url = "https://api.hyperliquid.xyz"
    supports_testnet = True

    def default_coins(self):
        return ["BTC", "ETH", "SOL"]

    def _info(self, payload):
        r = self.session.post(f"{self.base_url}/info", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def candles(self, coin, tf_min, limit=300):
        interval = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 240: "4h", 1440: "1d"}.get(int(tf_min), f"{int(tf_min)}m")
        now_ms = int(time.time() * 1000)
        span_ms = int(tf_min) * 60_000
        data = self._info({
            "type": "candleSnapshot",
            "req": {"coin": coin.upper(), "interval": interval, "startTime": now_ms - (limit + 5) * span_ms, "endTime": now_ms},
        })
        rows = [(b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0)) for b in (data or [])]
        return normalize_candles(rows, tf_min, limit=limit)

    def mids(self):
        data = self._info({"type": "allMids"})
        return {k: float(v) for k, v in (data or {}).items() if v and "/" not in k}

    def quote(self, coin):
        book = self._info({"type": "l2Book", "coin": coin.upper()})
        levels = book.get("levels") or [[], []]
        if not levels[0] or not levels[1]:
            m = self.mids().get(coin.upper(), 0.0)
            return {"bid": m, "ask": m, "last": m}
        bid, ask = float(levels[0][0]["px"]), float(levels[1][0]["px"])
        return {"bid": bid, "ask": ask, "last": (bid + ask) / 2.0}
