"""공모 경매 and 거부 bots."""

import random as _r
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.models import MarketAsset, MarketEvent, Order, Trade, User
from app.security import utcnow
from app.services import bots, krx, reconciliation
from app.services.listing import get_market_maker
from app.services.orders import lock_asset
from tests.conftest import list_demo_asset


def test_ipo_auction_clears_at_the_floor_when_thin_and_higher_when_hot(make_user, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    aid = list_demo_asset(db, symbol="DIPO", price=1_000, shares=10_000)
    a = db.get(MarketAsset, aid)
    assert a.vi_kind == "ipo" and a.vi_until > utcnow()
    mm = get_market_maker(db)
    offer = db.execute(select(Order).where(Order.asset_id == aid, Order.user_id == mm.id, Order.side == "sell",
                                           Order.limit_price == 1_000)).scalars().all()
    assert sum(o.quantity for o in offer) == 1_000  # 10% of the shares at the 공모가
    # bids come in: hot demand, more than the offer, some well above the floor
    users = [make_user() for _ in range(3)]
    for u, (qty, px) in zip(users, ((750, 1_050), (400, 1_100), (250, 1_000))):
        r = u.order(aid, "buy", qty, price=px)
        assert r.status_code == 201 and r.json()["order"]["status"] == "scheduled", r.text
    ind = users[0].get(f"/api/assets/{aid}/auction").json()
    assert ind["kind"] == "ipo" and ind["demand"] == 1_400 and ind["bidders"] == 3 and ind["price"] > 1_000
    a = lock_asset(db, aid)
    out = krx.end_vi(db, a, a.vi_until + timedelta(seconds=1))
    db.commit()
    assert out["kind"] == "ipo" and out["price"] > 1_000 and out["volume"] > 0
    assert db.get(MarketAsset, aid).vi_until is None
    ev = db.execute(select(MarketEvent).where(MarketEvent.asset_id == aid, MarketEvent.event_type == "ipo_result")).scalar_one()
    assert ev.details_json["demand"] == 1_400 and ev.details_json["competition"] == 1.4
    news = users[0].get("/api/notifications").json()
    assert any(n["kind"] == "ipo_result" for n in news)
    assert reconciliation.reconcile(db).status == "ok"


def test_ipo_thin_demand_clears_at_the_floor(make_user, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    aid = list_demo_asset(db, symbol="DTHIN", price=5_000, shares=200_000)
    u = make_user()
    u.order(aid, "buy", 100, price=5_500)
    a = lock_asset(db, aid)
    out = krx.end_vi(db, a, a.vi_until + timedelta(seconds=1))
    db.commit()
    assert out["price"] == 5_000 and out["volume"] == 100
    uid = db.execute(select(User.id).where(User.username == u.username)).scalar_one()
    assert {t.execution_price for t in db.query(Trade).filter_by(asset_id=aid, buyer_id=uid)} == {5_000}


def test_bots_bid_in_the_auction_and_tycoons_exist(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    users = bots.ensure_bots(db)
    db.commit()
    tycoons = [p for p in bots.PERSONAS if p.kind == "tycoon"]
    assert len(tycoons) >= 3 and all(p.capital >= 10_000_000_000 for p in tycoons)
    aid = list_demo_asset(db, symbol="DBID", price=8_000, shares=300_000)
    now = utcnow()
    for i in range(30):
        bots.tape_tick(db, [aid], now=now + timedelta(seconds=4 * i), rng=_r.Random(i))
    bids = db.execute(select(Order).where(Order.asset_id == aid, Order.status == "scheduled",
                                          Order.status_reason == krx.VI_REASON)).scalars().all()
    assert bids and all(o.side == "buy" for o in bids)
    assert reconciliation.reconcile(db).status == "ok"
    assert len(users) == len(bots.PERSONAS)


def test_products_launch_when_criteria_are_met_and_trade_at_nav(make_user, db):
    from app.models import Account, Product
    from app.services import products

    for i, sym in enumerate(("PA", "PB", "PC", "PD")):
        list_demo_asset(db, symbol=f"D{sym}", price=5_000 + 1_000 * i, shares=100_000)
    u = make_user()
    assert not [p for p in u.get("/api/products").json() if p["code"] == "YTX-TOP5"]  # 4 stocks: not yet
    list_demo_asset(db, symbol="DPE", price=20_000, shares=100_000)
    lst = u.get("/api/products").json()
    top = next(p for p in lst if p["code"] == "YTX-TOP5")
    assert top["nav"] in range(9_990, 10_011) and len(top["components"]) == 5
    assert abs(sum(c["weight"] for c in top["components"]) - 100) < 1
    uid = db.execute(select(User.id).where(User.username == u.username)).scalar_one()
    cash = db.get(Account, uid).cash_balance
    r = u.post(f"/api/products/{top['id']}/trade", json={"side": "buy", "units": 10})
    assert r.status_code == 200, r.text
    nav, fee = r.json()["nav"], r.json()["fee"]
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash - nav * 10 - fee
    # the basket moves with its stocks
    a = db.execute(select(MarketAsset).where(MarketAsset.symbol == "DPE")).scalar_one()
    a.current_price = 30_000
    db.commit()
    after = next(p for p in u.get("/api/products").json() if p["code"] == "YTX-TOP5")
    assert after["nav"] > top["nav"] and after["mine"]["units"] == 10 and after["mine"]["pnl"] > 0
    assert u.get("/api/account").json()["positions_value"] >= after["nav"] * 10
    r = u.post(f"/api/products/{top['id']}/trade", json={"side": "sell", "units": 11})
    assert r.json()["error"]["code"] == "INSUFFICIENT_UNITS"
    assert u.post(f"/api/products/{top['id']}/trade", json={"side": "sell", "units": 10}).status_code == 200
    assert reconciliation.reconcile(db).status == "ok"
    assert db.query(Product).filter_by(code="YTX-TOP5").count() == 1
    assert any(n["kind"] == "product" for n in u.get("/api/news").json())


def test_bots_fill_an_offering_instead_of_leaving_it_short(db, monkeypatch):
    """The bots' bids follow a target demand spread over the time left, so a normal deal is
    oversubscribed by the end even with few ticks."""
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    monkeypatch.setattr(bots._sysrand, "random", lambda: 0.5)  # not one of the cold deals
    bots.ensure_bots(db)
    db.commit()
    aid = list_demo_asset(db, symbol="DHOT", price=10_000, shares=600_000)
    a = db.get(MarketAsset, aid)
    end = a.vi_until
    # only 60 ticks over the 30 minutes (a slow server): bids must still add up
    for i in range(60):
        bots.tape_tick(db, [aid], now=end - timedelta(seconds=1800 - 30 * i), rng=_r.Random(i))
    db.expire_all()
    ind = krx.indicative(db, db.get(MarketAsset, aid))
    assert ind["offer"] == 60_000 and ind["competition"] >= 1.0, ind
    a = lock_asset(db, aid)
    out = krx.end_vi(db, a, end + timedelta(seconds=1))
    db.commit()
    assert out["volume"] >= 59_000 and out["price"] >= 10_000
    assert reconciliation.reconcile(db).status == "ok"


def test_unsold_offering_does_not_wall_the_price(make_user, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    aid = list_demo_asset(db, symbol="DWALL", price=1_000, shares=20_000)
    u = make_user()
    u.order(aid, "buy", 100, price=1_000)  # 100 of 2,000 offered: undersubscribed
    a = lock_asset(db, aid)
    krx.end_vi(db, a, a.vi_until + timedelta(seconds=1))
    db.commit()
    mm = get_market_maker(db)
    asks = db.execute(select(Order.limit_price, Order.remaining_quantity).where(
        Order.asset_id == aid, Order.user_id == mm.id, Order.side == "sell", Order.status.in_(("open", "partially_filled")))
        .order_by(Order.limit_price)).all()
    assert asks and asks[0][0] > 1_000 and max(q for _, q in asks) < 1_900  # a ladder, not the leftover 1,900-share wall
    # a buy now walks the ladder and moves the price
    assert u.order(aid, "buy", 300).status_code == 201
    db.expire_all()
    assert db.get(MarketAsset, aid).current_price > 1_000
    assert reconciliation.reconcile(db).status == "ok"


def test_a_leftover_ipo_wall_is_cleared(make_user, db, monkeypatch):
    """A stock listed before the fix kept its unsold offering at the 공모가: the cleanup removes it."""
    from app.services.listing import clear_ipo_walls

    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    aid = list_demo_asset(db, symbol="DOLD", price=1_000, shares=20_000)
    a = db.get(MarketAsset, aid)
    a.vi_until, a.vi_kind = None, None  # the auction "ended" the old way, wall still on the book
    db.commit()
    assert clear_ipo_walls(db) == 1
    mm = get_market_maker(db)
    left = db.execute(select(Order).where(Order.asset_id == aid, Order.user_id == mm.id,
                                          Order.status.in_(("open", "partially_filled")),
                                          Order.idempotency_key.like("mm:ipo:%"))).first()
    assert left is None and clear_ipo_walls(db) == 0
    assert reconciliation.reconcile(db).status == "ok"


def test_a_hot_offering_prices_higher_and_runs_after_listing(db, monkeypatch):
    """경쟁률이 높으면: the clearing price is well above the floor, and the stock keeps climbing."""
    monkeypatch.setattr(get_settings(), "ipo_auction_minutes", 30)
    monkeypatch.setattr(get_settings(), "vi_enabled", False)  # watch the run itself, not VI pauses
    bots.ensure_bots(db)
    db.commit()
    aid = list_demo_asset(db, symbol="DPOP", price=10_000, shares=2_000_000, debut=True)
    bots._ipo_targets[aid] = {"demand": 0, "ratio": 4.0}  # a 4:1 deal
    offer = 200_000
    bots._ipo_targets[aid]["demand"] = offer * 4
    end = db.get(MarketAsset, aid).vi_until
    for i in range(60):
        bots.tape_tick(db, [aid], now=end - timedelta(seconds=1800 - 30 * i), rng=_r.Random(i))
    bots.tape_tick(db, [aid], now=end + timedelta(seconds=1), rng=_r.Random(999))  # the auction closes
    db.expire_all()
    ipo_price = db.get(MarketAsset, aid).current_price
    for i in range(450):  # 30 minutes of trading after listing
        bots.tape_tick(db, [aid], now=end + timedelta(seconds=4 * (i + 1)), rng=_r.Random(1000 + i))
    db.expire_all()
    after = db.get(MarketAsset, aid).current_price
    assert ipo_price >= 11_000, ipo_price  # 확정 공모가 well above the 10,000 floor
    # the rush after listing is set up in proportion to the competition (the size of the run itself
    # varies from simulation to simulation, so it is not asserted as a number)
    assert bots._debut[aid][0] >= 0.2 and bots._trends[aid]["drift"] > 0.1, (bots._debut.get(aid), bots._trends.get(aid))
    assert after >= ipo_price * 0.97, (ipo_price, after)  # and it did not fall back to the floor
    assert reconciliation.reconcile(db).status == "ok"
