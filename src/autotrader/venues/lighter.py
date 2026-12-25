"""Lighter public market-data adapter (read-only mainnet.zklighter.elliot.ai)."""
import time

from .base import VenueAdapter, normalize_candles

RESOLUTIONS = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 240: "4h", 720: "12h", 1440: "1d"}


class LighterAdapter(VenueAdapter):
    venue_id = "lighter"
    display_name = "Lighter"
    base_url = "https://mainnet.zklighter.elliot.ai"
    supports_testnet = True

    def __init__(self, timeout=10.0):
        super().__init__(timeout=timeout)
        self._market_ids = {}

    def default_coins(self):
        return ["BTC", "ETH", "SOL"]

    def _fetch_markets_map(self):
        data = self._get_json("/api/v1/orderBooks", params={"filter": "perp"})
        out = {}
        for b in data.get("order_books") or []:
            if b.get("market_type") == "perp" and b.get("status") == "active" and b.get("symbol"):
                out[b["symbol"]] = b["symbol"]
                self._market_ids[b["symbol"]] = int(b["market_id"])
        return out

    def market_id_for(self, coin):
        self.markets_map()
        sym = coin.upper()
        if sym not in self._market_ids:
            raise KeyError(f"{sym} not found among active Lighter perp markets")
        return self._market_ids[sym]

    def symbol_for(self, coin):
        return self.markets_map().get(coin.upper(), coin.upper())

    def candles(self, coin, tf_min, limit=300):
        res = RESOLUTIONS.get(int(tf_min), f"{int(tf_min)}m")
        now_ms = int(time.time() * 1000)
        span_ms = int(tf_min) * 60_000
        n = min(max(int(limit) + 8, 20), 480)
        data = self._get_json(
            "/api/v1/candles",
            params={
                "market_id": self.market_id_for(coin),
                "resolution": res,
                "start_timestamp": now_ms - (n + 8) * span_ms,
                "end_timestamp": now_ms,
                "count_back": n,
            },
        )
        rows = [(b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0.0) or 0.0) for b in (data.get("c") or [])]
        return normalize_candles(rows, tf_min, limit=limit)

    def mids(self):
        data = self._get_json("/api/v1/orderBookDetails", params={"filter": "perp"})
        out = {}
        for row in data.get("order_book_details") or []:
            sym = row.get("symbol")
            if not sym or "/" in sym:
                continue
            mp = row.get("mark_price") or row.get("last_trade_price")
            if mp is not None and float(mp) > 0:
                out[sym] = float(mp)
        return out

    def quote(self, coin):
        data = self._get_json("/api/v1/orderBookOrders", params={"market_id": self.market_id_for(coin), "limit": 5})
        bids, asks = data.get("bids") or [], data.get("asks") or []
        if not bids or not asks:
            m = self.mids().get(coin.upper(), 0.0)
            return {"bid": m, "ask": m, "last": m}
        bid, ask = float(bids[0]["price"]), float(asks[0]["price"])
        return {"bid": bid, "ask": ask, "last": (bid + ask) / 2.0}
