"""dYdX v4 Chain public indexer market-data adapter (read-only)."""
from datetime import datetime

from .base import VenueAdapter, normalize_candles

RESOLUTIONS = {
    1: "1MIN",
    5: "5MINS",
    15: "15MINS",
    30: "30MINS",
    60: "1HOUR",
    240: "4HOURS",
    1440: "1DAY",
}


class DydxAdapter(VenueAdapter):
    venue_id = "dydx"
    display_name = "dYdX Chain"
    base_url = "https://indexer.dydx.trade/v4"
    supports_testnet = True

    def default_coins(self):
        return ["BTC", "ETH", "SOL"]

    def _fetch_markets_map(self):
        data = self._get_json("/perpetualMarkets")
        out = {}
        for m in (data.get("markets") or {}).values():
            t = m.get("ticker", "")
            if m.get("status") == "ACTIVE" and t.endswith("-USD"):
                out[t.split("-")[0]] = t
        return out

    def symbol_for(self, coin):
        return self.markets_map().get(coin.upper(), f"{coin.upper()}-USD")

    def candles(self, coin, tf_min, limit=300):
        res = RESOLUTIONS.get(int(tf_min), f"{int(tf_min)}MINS")
        sym = self.symbol_for(coin)
        data = self._get_json(f"/candles/perpetualMarkets/{sym}", params={"resolution": res, "limit": min(max(int(limit) + 2, 5), 1000)})
        rows = []
        for c in data.get("candles") or []:
            started = c.get("startedAt")
            if not started:
                continue
            t_ms = int(datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp() * 1000)
            vol = c.get("baseTokenVolume") or c.get("usdVolume") or 0
            rows.append((t_ms, c["open"], c["high"], c["low"], c["close"], vol))
        return normalize_candles(rows, tf_min, limit=limit)

    def mids(self):
        data = self._get_json("/perpetualMarkets")
        out = {}
        for m in (data.get("markets") or {}).values():
            t = m.get("ticker", "")
            if m.get("status") == "ACTIVE" and t.endswith("-USD") and m.get("oraclePrice"):
                px = float(m["oraclePrice"])
                if px > 0:
                    out[t.split("-")[0]] = px
        return out

    def quote(self, coin):
        sym = self.symbol_for(coin)
        book = self._get_json(f"/orderbooks/perpetualMarket/{sym}")
        bids, asks = book.get("bids") or [], book.get("asks") or []
        if not bids or not asks:
            m = self.mids().get(coin.upper(), 0.0)
            return {"bid": m, "ask": m, "last": m}
        bid, ask = float(bids[0]["price"]), float(asks[0]["price"])
        return {"bid": bid, "ask": ask, "last": (bid + ask) / 2.0}
