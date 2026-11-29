"""ETN, 커버드콜, 원자재, 옵션, 스왑."""

from datetime import timedelta

from sqlalchemy import select

from app.models import Account, MarketAsset, OptionPosition, Product, User
from app.security import utcnow
from app.services import options, products, reconciliation, swaps
from tests.conftest import list_demo_asset


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def _price(db, aid, p):
    db.get(MarketAsset, aid).current_price = p
    db.commit()


def test_commodities_move_and_trade(make_user, db):
    u = make_user()
    lst = u.get("/api/products").json()
    gold = next(p for p in lst if p["code"] == "CMD-GOLD")
    assert gold["kind"] == "commodity" and gold["nav"] == 140_000 and gold["info"]["unit"] == "1g"
    p = db.get(Product, gold["id"])
    st = dict(p.state)
    st["last"] = (utcnow() - timedelta(days=1)).isoformat()
    p.state = st
    db.commit()
    products.tick(db)
    db.commit()
    db.expire_all()
    assert db.get(Product, gold["id"]).state["nav"] != 140_000  # a day of random walk
    assert u.post(f"/api/products/{gold['id']}/trade", json={"side": "buy", "units": 2}).status_code == 200
    assert u.get(f"/api/products/{gold['id']}/history").json()
    assert reconciliation.reconcile(db).status == "ok"


def test_etn_and_covered_call_follow_the_index(make_user, db):
    aids = [list_demo_asset(db, symbol=f"DE{i}", price=10_000, shares=100_000) for i in range(5)]
    u = make_user()
    u.get("/api/products")  # launches TOP5, then the ETNs and the covered call
    lst = {p["code"]: p for p in u.get("/api/products").json()}
    assert {"ETN-TOP5-2X", "ETN-TOP5-INV", "CC-TOP5"} <= set(lst)
    u.post(f"/api/products/{lst['CC-TOP5']['id']}/trade", json={"side": "buy", "units": 10})
    for aid in aids:
        _price(db, aid, 11_000)  # the index +10%
    products.tick(db)
    db.commit()
    lst = {p["code"]: p for p in u.get("/api/products").json()}
    assert lst["ETN-TOP5-2X"]["nav"] == 12_000 and lst["ETN-TOP5-INV"]["nav"] == 9_000
    assert lst["CC-TOP5"]["nav"] == 10_200  # upside capped at 2% this week
    # 분배금 the next day
    cc = db.get(Product, lst["CC-TOP5"]["id"])
    st = dict(cc.state)
    st["paid_day"] = "2000-01-01"
    cc.state = st
    db.commit()
    uid = _uid(db, u)
    cash = db.get(Account, uid).cash_balance
    assert products.tick(db)["distributions"] == 1
    db.commit()
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash + int(10 * 10_200 * products.CC_PREMIUM_DAILY)
    assert reconciliation.reconcile(db).status == "ok"


def test_options_price_buy_sell_and_expire(make_user, db, asset):
    u = make_user()
    ch = u.get(f"/api/options/{asset}/chain").json()
    assert ch["contract_size"] == 10 and len(ch["series"]) == 3
    atm = next(r for r in ch["series"][2]["strikes"] if r["strike"] == 10_000)
    assert atm["call"] > 0 and atm["put"] > 0
    assert options.bs_price("call", 100, 80, 0, 0.05) == 20  # at expiry: intrinsic value
    r = u.post("/api/options", json={"asset_id": asset, "kind": "call", "strike": 10_000, "expiry": "주간물", "contracts": 2})
    assert r.status_code == 201, r.text
    call_id = r.json()["id"]
    put = u.post("/api/options", json={"asset_id": asset, "kind": "put", "strike": 10_000, "expiry": "당일물", "contracts": 1}).json()
    _price(db, asset, 11_000)
    mine = {o["id"]: o for o in u.get(f"/api/options?asset_id={asset}").json()}
    assert mine[call_id]["pnl"] > 0 and mine[put["id"]]["pnl"] < 0
    sold = u.post(f"/api/options/{call_id}/sell").json()
    assert sold["payout"] > 0 and sold["pnl"] > 0
    # the put expires: price 11,000 > strike, worth nothing
    p = db.get(OptionPosition, put["id"])
    p.expiry = utcnow() - timedelta(seconds=1)
    db.commit()
    assert options.settle_due(db) == 1
    db.commit()
    assert db.get(OptionPosition, put["id"]).status == "expired" and db.get(OptionPosition, put["id"]).payout == 0
    assert u.post("/api/options", json={"asset_id": asset, "kind": "call", "strike": 10_001, "expiry": "주간물", "contracts": 1}).json()["error"]["code"] == "INVALID_SERIES"
    assert reconciliation.reconcile(db).status == "ok"


def test_swaps_trs_and_pair_with_liquidation(make_user, db, asset):
    other = list_demo_asset(db, symbol="DSWB", price=5_000, shares=100_000)
    u = make_user()
    trs = u.post("/api/swaps", json={"receive_asset_id": asset, "notional": 1_000_000}).json()
    assert trs["margin"] == 200_000
    pair = u.post("/api/swaps", json={"receive_asset_id": asset, "pay_asset_id": other, "notional": 1_000_000}).json()
    _price(db, asset, 10_500)  # A +5%
    _price(db, other, 5_100)   # B +2%
    items = {s["id"]: s for s in u.get("/api/swaps").json()["items"]}
    assert 49_000 <= items[trs["id"]]["pnl"] <= 50_000  # +5% minus a sliver of fixed rate
    assert items[pair["id"]]["pnl"] == 30_000  # A beat B by 3%
    out = u.post(f"/api/swaps/{pair['id']}/close").json()
    assert out["pnl"] == 30_000 - 500
    _price(db, asset, 8_300)  # −17%: the TRS lost 85% of its margin
    assert swaps.liquidate_due(db) == 1
    db.commit()
    assert any(n["kind"] == "swap_liquidated" for n in u.get("/api/notifications").json())
    assert u.post("/api/swaps", json={"receive_asset_id": asset, "pay_asset_id": asset, "notional": 1_000_000}).json()["error"]["code"] == "SAME_ASSET"
    assert reconciliation.reconcile(db).status == "ok"
