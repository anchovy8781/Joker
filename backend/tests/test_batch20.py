"""Market sizing: deep books, size limits against manipulation, the 300억 minimum, obscure channels, IPO coverage."""

import random as _r
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import MarketAsset, Order, User
from app.security import utcnow
from app.services import bots, channel_lookup, krx, liquidity, reconciliation
from app.services.listing import get_market_maker, requote_market_maker
from app.services.orders import lock_asset
from tests.conftest import give_shares, list_demo_asset


@pytest.fixture
def sized(monkeypatch):
    s = get_settings()
    for k, v in (("mm_depth_bps", 4), ("market_guards", True), ("min_market_cap", 30_000_000_000),
                 ("listing_min_subscribers", 100_000)):
        monkeypatch.setattr(s, k, v)


def test_book_depth_follows_market_cap(db, sized):
    small = list_demo_asset(db, symbol="DSML", price=1_000, shares=1_000_000)  # 10억: depth of a 300억 stock
    big = list_demo_asset(db, symbol="DBIG", price=100_000, shares=10_000_000)  # 1조
    mm = get_market_maker(db)
    for aid in (small, big):
        requote_market_maker(db, aid)
    db.commit()

    def side_value(aid, side):
        return sum(q * p for p, q in db.execute(select(Order.limit_price, Order.remaining_quantity).where(
            Order.asset_id == aid, Order.user_id == mm.id, Order.side == side, Order.status == "open")).all())

    a_small, a_big = db.get(MarketAsset, small), db.get(MarketAsset, big)
    assert liquidity.effective_cap(a_small) == 30_000_000_000
    assert liquidity.book_level_value(a_big) == 100_000 * 10_000_000 * 4 / 10_000
    assert side_value(small, "buy") > 100_000_000  # > 1억 on each side even for the small cap
    assert side_value(big, "buy") > 10 * side_value(small, "buy") > 0


def test_one_player_cannot_move_a_deep_stock_or_hoard_it(make_user, db, sized):
    aid = list_demo_asset(db, symbol="DMAN", price=10_000, shares=3_000_000)  # 300억
    requote_market_maker(db, aid)
    db.commit()
    u = make_user()
    before = db.get(MarketAsset, aid).current_price
    assert u.order(aid, "buy", 90).status_code == 201  # ~0.9M credits: the whole grant
    db.expire_all()
    assert abs(db.get(MarketAsset, aid).current_price - before) / before < 0.01
    big = u.order(aid, "buy", 20_000, price=10_000).json()["error"]  # 2억 > 0.5% of the cap (1.5억)
    assert big["code"] == "ORDER_TOO_LARGE"
    uid = db.execute(select(User.id).where(User.username == u.username)).scalar_one()
    give_shares(db, uid, aid, 5)
    # holding limit: 5% of 3,000,000 shares = 150,000
    a = db.get(MarketAsset, aid)
    a.shares_outstanding = 2_000  # tiny float for the check: 5% = 100 shares; the player holds 95
    db.commit()
    assert u.order(aid, "buy", 10, price=a.current_price).json()["error"]["code"] == "HOLDING_LIMIT"


def test_futures_and_swaps_are_capped_by_market_cap(make_user, db, sized):
    aid = list_demo_asset(db, symbol="DFUT", price=10_000, shares=3_000_000)
    u = make_user()
    assert u.post("/api/futures", json={"asset_id": aid, "side": "long", "qty": 50, "leverage": 10}).status_code == 201
    r = u.post("/api/futures", json={"asset_id": aid, "side": "long", "qty": 40_000, "leverage": 10}).json()
    assert r["error"]["code"] == "POSITION_LIMIT"  # 4억 > 1% of 300억
    r = u.post("/api/swaps", json={"receive_asset_id": aid, "notional": 400_000_000}).json()
    assert r["error"]["code"] == "POSITION_LIMIT"


def test_listing_minimum_cap_and_obscure_channels(sized):
    for subs in (100_000, 400_000, 2_000_000, 50_000_000):
        t = channel_lookup.listing_terms(subs, subs * 200)
        assert t["market_cap"] >= 30_000_000_000, (subs, t)
        assert 1_000 <= t["initial_price"] <= 150_000
    assert channel_lookup.eligibility(99_999)["eligible"] is False
    assert "100,000" in channel_lookup.eligibility(99_999)["reason"]
    assert channel_lookup.eligibility(100_000)["eligible"] and channel_lookup.eligibility(None)["eligible"]


def test_every_offering_is_covered(db, monkeypatch, sized):
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    bots.ensure_bots(db)
    db.commit()
    for i, shares in enumerate((3_000_000, 6_000_000)):
        aid = list_demo_asset(db, symbol=f"DCOV{i}", price=10_000, shares=shares)
        end = db.get(MarketAsset, aid).vi_until
        for k in range(60):
            bots.tape_tick(db, [aid], now=end - timedelta(seconds=1800 - 30 * k), rng=_r.Random(k))
        db.expire_all()
        ind = krx.indicative(db, db.get(MarketAsset, aid))
        assert ind["competition"] >= 1.0, ind
        a = lock_asset(db, aid)
        krx.end_vi(db, a, end + timedelta(seconds=1))
        db.commit()
    assert reconciliation.reconcile(db).status == "ok"


def test_price_manipulation_is_flagged(make_user, db):
    from app.models import MarketBar, RiskEvent, Trade
    from app.services import risk

    aid = list_demo_asset(db, symbol="DPUMP", price=10_000, shares=1_000_000)
    u = make_user()
    uid = db.execute(select(User.id).where(User.username == u.username)).scalar_one()
    mm = get_market_maker(db)
    now = utcnow()
    for i, px in enumerate((10_000, 10_300, 10_700)):
        db.add(MarketBar(asset_id=aid, interval="1m", timestamp=now.replace(second=0, microsecond=0) - timedelta(minutes=10 - i),
                         open_price=px, high_price=px, low_price=px, close_price=px, volume=10, turnover=px * 10, trade_count=1))
    o = db.execute(select(Order.id)).scalars().first()
    db.add(Trade(trade_uid=__import__("uuid").uuid4(), asset_id=aid, buy_order_id=o, sell_order_id=o, buyer_id=uid,
                 seller_id=mm.id, quantity=500, execution_price=10_700, buyer_fee=0, seller_fee=0, taker_side="buy",
                 seller_realized_pnl=0, seller_fee_waived=False, executed_at=now - timedelta(minutes=3)))
    db.commit()
    assert risk.scan(db)["created"] >= 1
    ev = db.execute(select(RiskEvent).where(RiskEvent.event_type == "price_manipulation")).scalar_one()
    assert ev.user_id == uid and ev.severity == "high"


def test_empty_books_are_healed_and_the_maker_is_funded_on_demand(db, sized):
    from app.models import Order
    from app.services.listing import heal_books

    aid = list_demo_asset(db, symbol="DHEAL", price=10_000, shares=3_000_000)
    mm = get_market_maker(db)
    # the maker has no cash at all, and the book has been wiped

    from app.services.orders import cancel_all_for_asset

    cancel_all_for_asset(db, aid, mm.id, "TEST_CLEAR")
    db.commit()
    assert db.execute(select(Order.id).where(Order.asset_id == aid, Order.status == "open")).first() is None
    assert heal_books(db) == 1
    db.commit()
    sides = {r[0] for r in db.execute(select(Order.side).where(Order.asset_id == aid, Order.user_id == mm.id,
                                                              Order.status == "open")).all()}
    assert sides == {"buy", "sell"}
    assert heal_books(db) == 0  # nothing left to heal


def test_players_have_no_maximum_order_quantity(make_user, db):
    aid = list_demo_asset(db, symbol="DQTY", price=1_000, shares=10_000_000)
    u = make_user()
    # more than the old 100,000-share cap is accepted by the validation (it fails only on cash here)
    r = u.order(aid, "buy", 250_000, price=1_000)
    assert r.json().get("error", {}).get("code") == "INSUFFICIENT_FUNDS", r.text
