"""금융상품: index products (ETF) that appear on their own once the market is big enough.

Each product is a fixed basket of stocks bought at launch for a NAV of 10,000; its price is
what the basket is worth now (Σ quantity × current price), so it moves with its stocks and is
never out of line with them. Players buy and sell whole units at the NAV plus a 0.1% fee
(credits leave and return through product_buy / product_sell ledger entries).

Products and when they launch (checked every few minutes):
  * YTX 대형주 TOP5     — 5+ tradable stocks: the five biggest by market cap, cap-weighted
  * YTX 인기 TOP5       — 5+ stocks with a popularity score: the five most popular, equal weight
  * YTX 신규상장        — 3+ stocks listed in the last 14 days: those, equal weight
  * {분야} 테마          — 3+ stocks in one channel category: equal weight
Baskets are never rebalanced (a later launch gets its own new basket), like a closed-end index.
"""

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Channel, MarketAsset, Product, ProductPosition, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry

BASE_NAV = 10_000
FEE_BPS = 10  # 0.1%
CATEGORY_LABEL = {"gaming": "게임", "music": "음악", "education": "교육", "comedy": "코미디", "cooking": "요리",
                  "fitness": "운동", "tech": "테크", "beauty": "뷰티", "vlog": "브이로그", "news": "뉴스"}


def _tradable(db: Session) -> list[tuple[MarketAsset, Channel]]:
    return db.execute(select(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id).where(
        Channel.listing_status == "listed", MarketAsset.trading_status == "active")).all()


def _basket(assets: list[MarketAsset], weights: list[float]) -> list[dict]:
    total = sum(weights)
    return [{"asset_id": a.id, "qty": BASE_NAV * w / total / max(1, a.current_price)} for a, w in zip(assets, weights)]


def _launch(db: Session, code: str, name: str, kind: str, description: str, assets: list[MarketAsset],
            weights: list[float]) -> Product | None:
    if db.execute(select(Product.id).where(Product.code == code)).first():
        return None
    p = Product(code=code, name=name, kind=kind, description=description, basket=_basket(assets, weights),
                base_nav=BASE_NAV)
    db.add(p)
    db.flush()
    return p


def ensure_products(db: Session) -> list[str]:
    """Launch every product whose criteria are now met (idempotent)."""
    rows = _tradable(db)
    launched = []
    assets = [a for a, _ in rows]
    if len(assets) >= 5:
        top = sorted(assets, key=lambda a: a.current_price * a.shares_outstanding, reverse=True)[:5]
        if _launch(db, "YTX-TOP5", "YTX 대형주 TOP5", "index", "시가총액 상위 5개 종목을 시가총액 비중대로 담았어요",
                   top, [a.current_price * a.shares_outstanding for a in top]):
            launched.append("YTX-TOP5")
    popular = [a for a in assets if a.popularity_score]
    if len(popular) >= 5:
        top = sorted(popular, key=lambda a: a.popularity_score, reverse=True)[:5]
        if _launch(db, "YTX-POP5", "YTX 인기 TOP5", "index", "인기도 상위 5개 종목을 같은 비중으로 담았어요", top, [1] * 5):
            launched.append("YTX-POP5")
    now = utcnow()
    fresh = [a for a, c in rows if c.listed_at and now - c.listed_at <= timedelta(days=14)]
    if len(fresh) >= 3:
        if _launch(db, f"YTX-NEW-{now:%Y%m}", f"YTX 신규상장 {now.month}월", "theme",
                   "최근 2주 안에 상장한 종목을 같은 비중으로 담았어요", fresh[:8], [1] * len(fresh[:8])):
            launched.append(f"YTX-NEW-{now:%Y%m}")
    by_cat: dict[str, list[MarketAsset]] = {}
    for a, c in rows:
        if c.category:
            by_cat.setdefault(c.category, []).append(a)
    for cat, group in by_cat.items():
        if len(group) >= 3:
            label = CATEGORY_LABEL.get(cat, cat)
            if _launch(db, f"THEME-{cat.upper()}"[:32], f"{label} 테마", "theme",
                       f"'{label}' 분야 채널 종목을 같은 비중으로 담았어요", group[:8], [1] * len(group[:8])):
                launched.append(cat)
    return launched


def _prices(db: Session, products: list[Product]) -> dict[int, MarketAsset]:
    ids = {b["asset_id"] for p in products for b in p.basket}
    return {a.id: a for a in db.execute(select(MarketAsset).where(MarketAsset.id.in_(ids))).scalars()} if ids else {}


def nav(p: Product, prices: dict[int, MarketAsset], previous: bool = False) -> int:
    return int(round(sum(b["qty"] * ((prices[b["asset_id"]].previous_price if previous else prices[b["asset_id"]].current_price)
                                     if b["asset_id"] in prices else 0) for b in p.basket)))


def listing(db: Session, user: User | None = None) -> list[dict]:
    ensure_products(db)
    products = db.execute(select(Product).order_by(Product.id)).scalars().all()
    prices = _prices(db, products)
    titles = dict(db.execute(select(MarketAsset.id, Channel.title).join(Channel, Channel.id == MarketAsset.channel_id)).all())
    mine = {}
    if user is not None:
        mine = {pp.product_id: pp for pp in db.execute(select(ProductPosition).where(
            ProductPosition.user_id == user.id)).scalars()}
    out = []
    for p in products:
        now_nav, prev = nav(p, prices), nav(p, prices, previous=True)
        total = max(1, now_nav)
        pp = mine.get(p.id)
        out.append({
            "id": p.id, "code": p.code, "name": p.name, "kind": p.kind, "description": p.description,
            "nav": now_nav, "change_pct": round((now_nav - prev) / prev * 100, 2) if prev else 0.0,
            "since_launch_pct": round((now_nav - p.base_nav) / p.base_nav * 100, 2), "created_at": p.created_at,
            "fee_bps": FEE_BPS,
            "components": [{"asset_id": b["asset_id"], "title": (titles.get(b["asset_id"]) or "").replace("[DEMO] ", ""),
                            "weight": round(b["qty"] * prices[b["asset_id"]].current_price / total * 100, 1)
                            if b["asset_id"] in prices else 0} for b in p.basket],
            "mine": {"units": pp.units, "value": pp.units * now_nav, "cost": pp.cost,
                     "pnl": pp.units * now_nav - pp.cost} if pp and pp.units else None,
        })
    return out


def trade(db: Session, user: User, product_id: int, side: str, units: int) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    if side not in ("buy", "sell") or not (1 <= units <= 10_000):
        raise AppError(422, "INVALID_ORDER", "수량은 1~10,000좌예요")
    p = db.get(Product, product_id)
    if p is None:
        raise AppError(404, "PRODUCT_NOT_FOUND", "상품을 찾을 수 없어요")
    price = nav(p, _prices(db, [p]))
    if price <= 0:
        raise AppError(409, "PRODUCT_UNAVAILABLE", "지금은 거래할 수 없어요")
    gross = price * units
    fee = -(-gross * FEE_BPS // 10_000)
    acct = lock_account(db, user.id)
    pos = db.execute(select(ProductPosition).where(ProductPosition.user_id == user.id,
                                                   ProductPosition.product_id == p.id).with_for_update()).scalar_one_or_none()
    if pos is None:
        pos = ProductPosition(user_id=user.id, product_id=p.id, units=0, cost=0, realized_pnl=0)
        db.add(pos)
        db.flush()
    if side == "buy":
        if acct.cash_balance - acct.reserved_cash < gross + fee:
            raise AppError(409, "INSUFFICIENT_FUNDS", "주문 가능 금액이 부족해요", {"required": gross + fee})
        post_entry(db, acct, entry_type="product_buy", amount=-(gross + fee), transaction_id=uuid.uuid4(),
                   reference_type="product", reference_id=p.id, memo=f"{p.name} {units}좌 매수 (NAV {price:,})")
        pos.units += units
        pos.cost += gross + fee
    else:
        if pos.units < units:
            raise AppError(409, "INSUFFICIENT_UNITS", f"보유 {pos.units}좌뿐이에요")
        cost_part = pos.cost * units // pos.units
        post_entry(db, acct, entry_type="product_sell", amount=gross - fee, transaction_id=uuid.uuid4(),
                   reference_type="product", reference_id=p.id, memo=f"{p.name} {units}좌 매도 (NAV {price:,})")
        pos.units -= units
        pos.cost -= cost_part
        pos.realized_pnl += gross - fee - cost_part
    db.flush()
    return {"product_id": p.id, "side": side, "units": units, "nav": price, "fee": fee, "holding": pos.units}


def holdings_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    """What each user's product units are worth now (for total equity)."""
    rows = db.execute(select(ProductPosition).where(ProductPosition.user_id.in_(user_ids),
                                                    ProductPosition.units > 0)).scalars().all()
    if not rows:
        return {}
    products = {p.id: p for p in db.execute(select(Product).where(Product.id.in_({r.product_id for r in rows}))).scalars()}
    prices = _prices(db, list(products.values()))
    out: dict[int, int] = {}
    for r in rows:
        out[r.user_id] = out.get(r.user_id, 0) + r.units * nav(products[r.product_id], prices)
    return out
