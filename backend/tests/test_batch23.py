"""배당락, 대차·공매도, 친구·DM, 장르 지수, 채널 인수 경매, 복귀 프리미엄, 지분율, 관리자 전용."""

from datetime import timedelta

from sqlalchemy import select, text

from app.models import Account, Channel, MarketAsset, MarketEvent, User
from app.security import utcnow
from app.services import collector, friends, genre, lending, reconciliation, season, takeover
from tests.conftest import give_shares, list_demo_asset


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def _cash(db, uid):
    db.expire_all()
    return db.get(Account, uid).cash_balance


def test_events_and_price_updates_are_admin_only(make_user, make_admin, db, asset):
    u, adm = make_user(), make_admin()
    assert u.get(f"/api/assets/{asset}/events").status_code in (401, 403)
    assert u.get(f"/api/assets/{asset}/price-updates").status_code in (401, 403)
    assert adm.get(f"/api/assets/{asset}/events").status_code == 200
    assert adm.get(f"/api/assets/{asset}/price-updates").status_code == 200


def test_ex_dividend_drops_the_price_and_pays_only_the_holders_of_the_ex_date(make_user, db):
    a = list_demo_asset(db, symbol="DEXD", price=10_000, shares=100_000)
    db.get(MarketAsset, a).popularity_score = 50  # the biggest tier: 1% a week
    holder, late = make_user(), make_user()
    h, l = _uid(db, holder), _uid(db, late)
    give_shares(db, h, a, 40)
    db.commit()
    assert season.dividend_bps(db.get(MarketAsset, a)) == 100
    assert season.declare(db) >= 1
    db.commit()
    assert season.apply_ex_dividends(db, force=True) == 1
    db.expire_all()
    assert db.get(MarketAsset, a).current_price < 10_000  # 배당락: the price drops by the dividend
    give_shares(db, l, a, 40)  # bought after the ex-date
    cash_h, cash_l = _cash(db, h), _cash(db, l)
    season.pay_dividends(db)
    db.commit()
    assert _cash(db, h) == cash_h + 40 * 100 and _cash(db, l) == cash_l
    assert season.pay_dividends(db) == 0
    assert reconciliation.reconcile(db).status == "ok"


def test_borrow_short_repay_and_balance(make_user, db):
    a = list_demo_asset(db, symbol="DLND", price=1_000, shares=1_000_000)
    user = make_user()
    uid = _uid(db, user)
    cash = _cash(db, uid)
    r = user.post("/api/lending/borrow", {"asset_id": a, "quantity": 100})
    assert r.status_code == 201, r.text
    loan = r.json()
    assert loan["collateral"] == 100 * 1_000 * 3 // 2
    bal = user.get(f"/api/assets/{a}/lending").json()
    assert bal["on_loan"] == 100 and bal["on_loan_pct"] > 0
    assert _cash(db, uid) == cash - loan["collateral"]
    rec = reconciliation.reconcile(db)
    assert rec.status == "ok", rec.mismatches if hasattr(rec, "mismatches") else rec.__dict__
    # repay in kind: the borrowed shares go back, the collateral comes back
    r = user.post(f"/api/lending/{loan['loan_id']}/repay")
    assert r.status_code == 200, r.text
    assert _cash(db, uid) == cash and user.get(f"/api/assets/{a}/lending").json()["on_loan"] == 0
    assert reconciliation.reconcile(db).status == "ok"
    # 공매도: borrow and sell at once, the loan stays open with the shares sold
    r = user.post("/api/lending/short", {"asset_id": a, "quantity": 20})
    assert r.status_code == 201, r.text
    assert user.get("/api/lending").json()[0]["status"] == "open"
    assert user.post(f"/api/lending/{r.json()['loan_id']}/repay").status_code == 409  # no shares to give back yet
    assert reconciliation.reconcile(db).status == "ok"


def test_loan_is_force_closed_when_the_price_runs_up(make_user, db):
    a = list_demo_asset(db, symbol="DLQD", price=1_000, shares=1_000_000)
    user = make_user()
    uid = _uid(db, user)
    assert user.post("/api/lending/short", {"asset_id": a, "quantity": 50}).status_code == 201
    asset = db.get(MarketAsset, a)
    asset.current_price = 1_400  # collateral 150% of 1,000 < 120% of 1,400
    db.commit()
    assert lending.liquidate_due(db) == 1
    db.commit()
    assert user.get("/api/lending").json()[0]["status"] == "liquidated"
    assert reconciliation.reconcile(db).status == "ok"
    assert _cash(db, uid) > 0


def test_friends_and_direct_messages(make_user, db):
    a, b, c = make_user(), make_user(), make_user()
    assert a.post("/api/friends/request", {"name": b.username}).status_code == 200
    assert a.post(f"/api/dm/{_uid(db, b)}", {"body": "안녕"}).status_code == 403  # not friends yet
    assert b.get("/api/friends").json()["incoming"][0]["name"] == a.username
    assert b.post(f"/api/friends/{_uid(db, a)}/accept").status_code == 200
    assert a.post(f"/api/dm/{_uid(db, b)}", {"body": "안녕하세요"}).status_code == 201
    assert b.get("/api/dm/unread").json()["unread"] == 1
    t = b.get(f"/api/dm/{_uid(db, a)}").json()
    assert t[0]["body"] == "안녕하세요" and t[0]["mine"] is False
    assert b.get("/api/dm/unread").json()["unread"] == 0
    assert c.get(f"/api/dm/{_uid(db, a)}").status_code == 403  # a stranger cannot read it
    assert a.post("/api/friends/request", {"name": a.username}).status_code == 422


def test_genre_index_is_chain_linked(db, make_user):
    list_demo_asset(db, symbol="DGEN1", price=10_000, shares=100_000)
    genre.update(db)
    db.commit()
    first = genre.overview(db)
    assert first and first[0]["value"] == 1000.0
    list_demo_asset(db, symbol="DGEN2", price=50_000, shares=100_000)  # a new stock must not make it jump
    genre.update(db, utcnow() + timedelta(minutes=5))
    db.commit()
    after = genre.overview(db)
    assert abs(after[0]["value"] - 1000.0) < 1.0


def test_takeover_auction_moves_the_lister_name(make_user, db):
    a = list_demo_asset(db, symbol="DTAK", price=10_000, shares=100_000)
    seller, bidder, rival = make_user(), make_user(), make_user()
    s, b, r = _uid(db, seller), _uid(db, bidder), _uid(db, rival)
    ch = db.get(Channel, db.get(MarketAsset, a).channel_id)
    ch.requested_by = s
    db.commit()
    assert bidder.post("/api/takeovers", {"asset_id": a, "min_bid": 10_000}).status_code == 403  # not the lister
    r1 = seller.post("/api/takeovers", {"asset_id": a, "min_bid": 10_000, "hours": 1})
    assert r1.status_code == 201, r1.text
    aid = r1.json()["id"]
    cb, cr, cs = _cash(db, b), _cash(db, r), _cash(db, s)
    assert bidder.post(f"/api/takeovers/{aid}/bid", {"amount": 5_000}).status_code == 422
    assert bidder.post(f"/api/takeovers/{aid}/bid", {"amount": 20_000}).status_code == 200
    assert rival.post(f"/api/takeovers/{aid}/bid", {"amount": 20_100}).status_code == 422  # under the 5% step
    assert rival.post(f"/api/takeovers/{aid}/bid", {"amount": 25_000}).status_code == 200
    assert _cash(db, b) == cb  # the outbid bidder got the money back
    db.execute(text("UPDATE takeover_auctions SET ends_at = now() - interval '1 minute' WHERE id = :i"), {"i": aid})
    db.commit()
    assert takeover.settle_due(db) == 1
    db.commit()
    db.expire_all()
    assert db.get(Channel, ch.id).requested_by == r  # the name moved over
    assert _cash(db, r) == cr - 25_000 and _cash(db, s) == cs + 25_000 - 1_250
    assert reconciliation.reconcile(db).status == "ok"


def test_comeback_premium_after_a_year_off(db):
    a = list_demo_asset(db, symbol="DCOM", price=10_000, shares=100_000)
    asset = db.get(MarketAsset, a)
    ch = db.get(Channel, asset.channel_id)
    now = utcnow()
    ch.content_mix = {"gap_days": 500, "latest_at": now.isoformat()}
    assert collector.detect_comeback(db, ch, asset, now) is True
    assert collector.detect_comeback(db, ch, asset, now) is False  # once
    ev = db.query(MarketEvent).filter_by(asset_id=a, event_type="comeback").one()
    assert float(ev.event_score) >= 0.8
    ch.content_mix = {"gap_days": 30, "latest_at": now.isoformat()}
    assert collector.detect_comeback(db, ch, asset, now + timedelta(days=1)) is False


def test_ownership_shows_each_holders_share(make_user, db):
    a = list_demo_asset(db, symbol="DOWN", price=10_000, shares=100_000)
    u = make_user()
    give_shares(db, _uid(db, u), a, 50)
    o = u.get(f"/api/assets/{a}/ownership").json()
    assert o["my_quantity"] == 50 and o["my_pct"] == 0.05
    assert o["top"][0]["pct"] == 0.05 and o["lending"]["on_loan"] == 0
