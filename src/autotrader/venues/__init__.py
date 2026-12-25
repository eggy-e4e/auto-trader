"""Perpetual DEX market-data adapters for paper sleeves.

All adapters in this release are read-only public market-data clients. No real
orders are signed or sent by these classes.
"""
from .base import VenueAdapter, assert_paper_only, normalize_candles


def get_venue(venue_id: str) -> VenueAdapter:
    vid = (venue_id or "").strip().lower()
    if vid == "hyperliquid":
        from .hyperliquid import HyperliquidAdapter
        return HyperliquidAdapter()
    if vid == "dydx":
        from .dydx import DydxAdapter
        return DydxAdapter()
    if vid == "aster":
        from .aster import AsterAdapter
        return AsterAdapter()
    if vid == "lighter":
        from .lighter import LighterAdapter
        return LighterAdapter()
    raise ValueError(f"Unknown perp venue {venue_id!r} (expected hyperliquid, dydx, aster, lighter)")


__all__ = ["VenueAdapter", "get_venue", "assert_paper_only", "normalize_candles"]
