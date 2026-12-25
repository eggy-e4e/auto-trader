"""Aster perpetuals public market-data adapter (read-only, BSC perps fapi v3)."""
from .base import VenueAdapter, normalize_candles

INTERVALS = {1: "1m", 3: "3m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 120: "2h", 240: "4h", 720: "12h", 1440: "1d"}


class AsterAdapter(VenueAdapter):
    venue_id = "aster"
    display_name = "Aster"
    base_url = "https://fapi.asterdex.com"
    supports_testnet = True

    def default_coins(self):
        return ["BTC", "ETH", "SOL"]

    def _fetch_markets_map(self):
        data = self._get_json("/fapi/v3/exchangeInfo")
        out = {}
        for s in data.get("symbols") or []:
            if s.get("contractType") == "PERPETUAL" and s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT":
                out[s["baseAsset"]] = s["symbol"]
        return out

    def symbol_for(self, coin):
        return self.markets_map().get(coin.upper(), f"{coin.upper()}USDT")

    def candles(self, coin, tf_min, limit=300):
        interval = INTERVALS.get(int(tf_min), f"{int(tf_min)}m")
        data = self._get_json(
            "/fapi/v3/klines",
            params={"symbol": self.symbol_for(coin), "interval": interval, "limit": min(max(int(limit) + 2, 5), 1500)},
        )
        rows = [(b[0], b[1], b[2], b[3], b[4], b[5]) for b in (data or [])]
        return normalize_candles(rows, tf_min, limit=limit)

    def mids(self):
        data = self._get_json("/fapi/v3/ticker/bookTicker")
        rev = {v: k for k, v in self.markets_map().items()}
        out = {}
        for item in data or []:
            coin = rev.get(item.get("symbol"))
            if coin:
                bid, ask = float(item["bidPrice"]), float(item["askPrice"])
                if bid > 0 and ask > 0:
                    out[coin] = (bid + ask) / 2.0
        return out

    def quote(self, coin):
        item = self._get_json("/fapi/v3/ticker/bookTicker", params={"symbol": self.symbol_for(coin)})
        bid, ask = float(item["bidPrice"]), float(item["askPrice"])
        return {"bid": bid, "ask": ask, "last": (bid + ask) / 2.0}
