"""How big and liquid a stock is, from its market cap (price × shares outstanding).

Popular channels list with more shares (see channel_lookup.listing_terms), so they carry
bigger market caps. A bigger stock trades like one: the market maker quotes a deeper book
(depth × L), the crowd trades larger orders (× √L — less than the depth grows, so big caps
move less per order), and its daily fundamental moves are damped (÷ √L). Small caps stay
thinner, jumpier and quicker to react — as on a real exchange.
"""

import math

from app.config import get_settings
from app.models import MarketAsset

REFERENCE_CAP = 10_000 * 1_000_000  # a 10,000-credit stock with 1M shares: L = 1


def factor(asset: MarketAsset) -> float:
    cap = max(1, asset.current_price or asset.reference_price) * max(1, asset.shares_outstanding)
    return max(0.5, min(3.0, (cap / REFERENCE_CAP) ** 0.25))


def effective_cap(asset: MarketAsset) -> int:
    """Market cap for sizing the book and the size limits: never below the 300억 listing minimum,
    so older, smaller stocks are not thinner than a new listing may be."""
    cap = max(1, asset.current_price or asset.reference_price) * max(1, asset.shares_outstanding)
    return max(cap, get_settings().min_market_cap)


def book_level_value(asset: MarketAsset) -> float:
    """Credits per market-maker ladder level near the touch: mm_depth_bps of the market cap, so the
    book holds ~0.5% of the cap within a percent of the price (a big stock cannot be pushed around)."""
    s = get_settings()
    if s.mm_depth_bps > 0:
        return effective_cap(asset) * s.mm_depth_bps / 10_000
    return s.mm_level_value * factor(asset)


def order_level_value(asset: MarketAsset) -> float:
    """The unit bot order sizes are drawn in."""
    s = get_settings()
    if s.mm_depth_bps > 0:
        return 0.4 * book_level_value(asset)
    return s.mm_level_value * math.sqrt(factor(asset))


def market_cap(asset: MarketAsset) -> int:
    return max(1, asset.current_price or asset.reference_price) * max(1, asset.shares_outstanding)


def volatility_scale(asset: MarketAsset) -> float:
    """Daily fundamental/sentiment moves: bigger for small caps, smaller for big ones."""
    return max(0.7, min(1.4, 1 / math.sqrt(factor(asset))))
