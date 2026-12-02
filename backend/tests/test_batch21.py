"""재상장, 비상 리셋 (즉시 상폐 후 재상장), 자동 비상, 비상 도구."""

from sqlalchemy import select

from app.models import Account, Channel, FuturesPosition, MarketAsset, OptionPosition, Order, Position, User
from app.services import listing, reconciliation
from app.services.listing import get_market_maker
from tests.conftest import give_shares, list_demo_asset


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def test_a_delisted_stock_can_be_listed_again(make_user, make_admin, db):
    admin, u = make_admin(), make_user()
    aid = list_demo_asset(db, symbol="DREL", price=10_000, shares=100_000)
    uid = _uid(db, u)
    give_shares(db, uid, aid, 20)
    assert u.post("/api/futures", json={"asset_id": aid, "side": "long", "qty": 10, "leverage": 5}).status_code == 201
    assert u.post("/api/options", json={"asset_id": aid, "kind": "call", "strike": 10_000, "expiry": "주간물", "contracts": 1}).status_code == 201
    out = admin.post(f"/api/admin/assets/{aid}/delist", json={"reason": "채널 폐쇄"}).json()
    assert out["holders_paid"] == 1
    db.expire_all()
    # derivatives on the stock were settled with it
    assert all(p.status == "closed" for p in db.query(FuturesPosition).filter_by(asset_id=aid))
    assert all(p.status == "expired" for p in db.query(OptionPosition).filter_by(asset_id=aid))
    assert db.get(Position, (uid, aid)).quantity == 0
    assert reconciliation.reconcile(db).status == "ok"
    ch = db.get(Channel, db.get(MarketAsset, aid).channel_id)
    assert ch.listing_status == "delisted"
    r = admin.post(f"/api/admin/channels/{ch.id}/approve", json={"reason": "재상장 승인", "initial_price": 12_000,
                                                                "shares_outstanding": 200_000})
    assert r.status_code == 201, r.text
    assert r.json()["asset_id"] == aid  # the same stock, same symbol
    db.expire_all()
    a = db.get(MarketAsset, aid)
    assert a.trading_status == "active" and a.symbol == "DREL" and a.reference_price == 12_000 and a.shares_outstanding == 200_000
    assert db.get(Channel, ch.id).listing_status == "listed"
    assert u.order(aid, "buy", 1, price=12_000).status_code == 201  # tradable again
    assert reconciliation.reconcile(db).status == "ok"


def test_a_player_can_request_a_delisted_channel_again(make_user, make_admin, db):
    admin, u = make_admin(), make_user()
    aid = list_demo_asset(db, symbol="DRQ", price=10_000, shares=100_000)
    ch = db.get(Channel, db.get(MarketAsset, aid).channel_id)
    ch.data_source, ch.youtube_channel_id = "youtube_api", "UC" + "r" * 22  # a real channel: requestable
    db.commit()
    admin.post(f"/api/admin/assets/{aid}/delist", json={"reason": "문제 발생"})
    r = u.post("/api/listing-requests", json={"channel": ch.youtube_channel_id, "use_ticket": False})
    assert r.status_code == 201, r.text
    db.expire_all()
    assert db.get(Channel, ch.id).listing_status == "pending" and db.get(Channel, ch.id).requested_by == _uid(db, u)
    assert admin.post(f"/api/admin/channels/{ch.id}/grant", json={"reason": "재상장 승인"}).status_code == 200
    assert u.post(f"/api/listing-requests/{ch.id}/list", json={}).status_code == 201
    db.expire_all()
    assert db.get(Channel, ch.id).listing_status == "listed" and db.get(MarketAsset, aid).trading_status == "active"


def test_reset_pays_holders_at_the_reference_price_and_relists_at_once(make_user, make_admin, db):
    admin, u = make_admin(), make_user()
    aid = list_demo_asset(db, symbol="DRST", price=10_000, shares=100_000)
    uid = _uid(db, u)
    give_shares(db, uid, aid, 30)
    a = db.get(MarketAsset, aid)
    a.current_price = 45_000  # a broken price (the stock is worth 10,000)
    db.commit()
    cash = db.get(Account, uid).cash_balance
    out = admin.post(f"/api/admin/assets/{aid}/reset", json={"reason": "가격 오류"}).json()
    assert out["relisted_at"] == 10_000 and out["holders_paid"] == 1
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash + 30 * 10_000  # settled at the reference, not 45,000
    a = db.get(MarketAsset, aid)
    assert a.trading_status == "active" and a.current_price == 10_000 and a.vi_until is None
    assert db.get(Channel, a.channel_id).listing_status == "listed"
    mm = get_market_maker(db)
    assert db.execute(select(Order.id).where(Order.asset_id == aid, Order.user_id == mm.id, Order.status == "open")).first()
    assert reconciliation.reconcile(db).status == "ok"


def test_emergency_scan_resets_a_corrupt_price_and_halts_a_broken_float(make_user, make_admin, db):
    make_admin()
    bad = list_demo_asset(db, symbol="DBAD", price=10_000, shares=100_000)
    odd = list_demo_asset(db, symbol="DODD", price=10_000, shares=100_000)
    fine = list_demo_asset(db, symbol="DFIN", price=10_000, shares=100_000)
    db.get(MarketAsset, bad).current_price = 90_000
    db.get(MarketAsset, odd).shares_outstanding = 100_500  # holdings no longer add up
    db.commit()
    out = listing.emergency_scan(db)
    db.commit()
    assert out == {"reset": ["DBAD"], "halted": ["DODD"]}
    db.expire_all()
    assert db.get(MarketAsset, bad).current_price == 10_000 and db.get(MarketAsset, bad).trading_status == "active"
    assert db.get(MarketAsset, odd).trading_status == "halted" and "EMERGENCY" in db.get(MarketAsset, odd).halt_reason
    assert db.get(MarketAsset, fine).trading_status == "active"
    admin_id = db.execute(select(User.id).where(User.role == "admin")).scalars().first()
    from app.models import Notification
    assert db.query(Notification).filter_by(user_id=admin_id, kind="emergency").count() == 2
    assert listing.emergency_scan(db) == {"reset": [], "halted": []}  # quiet once handled


def test_emergency_tools_cancel_requote_and_correct_the_price(make_user, make_admin, db):
    admin, u = make_admin(), make_user()
    aid = list_demo_asset(db, symbol="DTOOL", price=10_000, shares=100_000)
    u.order(aid, "buy", 1, price=9_000)  # a resting order of a player
    r = admin.post(f"/api/admin/assets/{aid}/emergency/cancel-orders", json={"reason": "점검"})
    assert r.status_code == 200 and r.json()["canceled"] >= 2
    db.expire_all()
    mm = get_market_maker(db)
    assert db.execute(select(Order.id).where(Order.asset_id == aid, Order.user_id == mm.id, Order.status == "open")).first()
    assert admin.post(f"/api/admin/assets/{aid}/emergency/requote", json={}).status_code == 200
    r = admin.post(f"/api/admin/assets/{aid}/emergency/price", json={"price": 10_500, "reason": "오류 보정"})
    assert r.status_code == 200 and r.json() == {"asset_id": aid, "old": 10_000, "new": 10_500}
    assert admin.post(f"/api/admin/assets/{aid}/emergency/price", json={"price": 0}).status_code == 422
    assert u.post(f"/api/admin/assets/{aid}/emergency/requote", json={}).status_code == 403
    ov = admin.get("/api/admin/emergency").json()
    assert ov["auto_reset"] is True and any(i["asset_id"] == aid and i["flags"] == [] for i in ov["items"])
    assert reconciliation.reconcile(db).status == "ok"
