"""선물거래 and operators never held by the risk checks."""

from sqlalchemy import select

from app.models import Account, FuturesPosition, MarketAsset, User
from app.services import futures, reconciliation


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def _set_price(db, aid, price):
    a = db.get(MarketAsset, aid)
    a.current_price = price
    db.commit()


def test_long_and_short_pay_out_with_leverage(make_user, db, asset):
    u = make_user()
    uid = _uid(db, u)
    cash0 = db.get(Account, uid).cash_balance
    r = u.post("/api/futures", json={"asset_id": asset, "side": "long", "qty": 50, "leverage": 5})
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    assert r.json()["margin"] == 100_000 and r.json()["liquidation_price"] == 8_400  # 10,000 × (1 − 0.8/5)
    s = u.post("/api/futures", json={"asset_id": asset, "side": "short", "qty": 10, "leverage": 1}).json()
    _set_price(db, asset, 10_500)
    book = u.get(f"/api/futures?asset_id={asset}").json()
    long_ = next(i for i in book["items"] if i["id"] == lid)
    short = next(i for i in book["items"] if i["id"] == s["id"])
    assert long_["pnl"] == 25_000 and long_["roe"] == 25.0 and short["pnl"] == -5_000
    assert u.get("/api/account").json()["total_equity"] > cash0  # open futures count in equity
    out = u.post(f"/api/futures/{lid}/close").json()
    assert out["exit_price"] == 10_500 and out["payout"] == 100_000 + 25_000 - 263
    assert u.post(f"/api/futures/{lid}/close").json()["error"]["code"] == "ALREADY_CLOSED"
    assert reconciliation.reconcile(db).status == "ok"


def test_losing_positions_are_liquidated_and_never_go_below_zero(make_user, db, asset):
    u = make_user()
    uid = _uid(db, u)
    pid = u.post("/api/futures", json={"asset_id": asset, "side": "long", "qty": 50, "leverage": 10}).json()["id"]
    _set_price(db, asset, 9_300)  # −7%: a 10x long has lost 70% of its margin — still open
    assert futures.liquidate_due(db) == 0
    _set_price(db, asset, 9_100)  # −9%: past 80% → liquidated
    assert futures.liquidate_due(db) == 1
    db.commit()
    p = db.get(FuturesPosition, pid)
    assert p.status == "liquidated" and p.exit_price == 9_100 and p.pnl < 0
    assert any(n["kind"] == "futures_liquidated" for n in u.get("/api/notifications").json())
    assert u.post("/api/futures", json={"asset_id": asset, "side": "long", "qty": 1, "leverage": 7}).json()["error"]["code"] == "INVALID_LEVERAGE"
    assert u.post("/api/futures", json={"asset_id": asset, "side": "long", "qty": 10_000, "leverage": 1}).json()["error"]["code"] == "INSUFFICIENT_FUNDS"
    assert reconciliation.reconcile(db).status == "ok"


def test_operator_orders_are_never_held_by_risk_checks(make_admin, db, asset):
    from app.services.risk import recompute_user_risk

    admin = make_admin()
    aid = db.execute(select(User.id).where(User.role == "admin")).scalars().first()
    u = db.get(User, aid)
    u.risk_level = "high"
    db.commit()
    r = admin.order(asset, "buy", 1, price=9_990)
    assert r.status_code != 423 and r.json().get("error", {}).get("code") != "ORDER_HELD_FOR_REVIEW", r.text
    assert recompute_user_risk(db, aid) == "low" and db.get(User, aid).risk_level == "low"
