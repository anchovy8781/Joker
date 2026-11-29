"""재미 요소: 닉네임, 상장자 표시, 출석 룰렛, 주가 예측, 시장 뉴스."""

from datetime import timedelta

from sqlalchemy import select, text

from app.models import Account, MarketAsset, Prediction, User
from app.security import utcnow
from app.services import fun, reconciliation


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def test_nickname_shows_in_chat_rankings_and_as_the_lister(make_user, make_admin, db):
    admin, u, other = make_admin(), make_user(), make_user()
    assert u.post("/api/me/nickname", json={"nickname": "a"}).json()["error"]["code"] == "INVALID_NICKNAME"
    assert u.post("/api/me/nickname", json={"nickname": "운영자짱"}).json()["error"]["code"] == "RESERVED_NICKNAME"
    assert u.post("/api/me/nickname", json={"nickname": "주식왕"}).json() == {"nickname": "주식왕"}
    assert other.post("/api/me/nickname", json={"nickname": "주식왕"}).json()["error"]["code"] == "NICKNAME_TAKEN"
    assert u.get("/api/auth/me").json()["nickname"] == "주식왕"
    assert any(r["username"] == "주식왕" for r in u.get("/api/leaderboard").json())
    msg = u.post("/api/chat/lobby/messages", json={"body": "안녕"})
    if msg.status_code == 201:
        assert msg.json()["username"] == "주식왕"
    # 상장자: request → approve → the stock page names the lister
    r = u.post("/api/listing-requests", json={"channel": "UC" + "k" * 22, "use_ticket": False})
    assert r.status_code == 201, r.text
    a = admin.post(f"/api/admin/channels/{r.json()['id']}/approve", json={"reason": "상장 승인"}).json()
    assert u.get(f"/api/assets/{a['asset_id']}").json()["listed_by"] == "주식왕"
    news = u.get("/api/news").json()
    assert any(n["kind"] == "listing" and "상장자 주식왕" in n["text"] for n in news)


def test_roulette_pays_once_a_day(make_user, db):
    u = make_user()
    uid = _uid(db, u)
    before = db.get(Account, uid).cash_balance
    st = u.get("/api/fun/roulette").json()
    assert st["spun_today"] is False and len(st["prizes"]) == 7
    r = u.post("/api/fun/roulette/spin")
    assert r.status_code == 200, r.text
    prize = r.json()
    assert u.post("/api/fun/roulette/spin").json()["error"]["code"] == "ALREADY_SPUN"
    db.expire_all()
    acct = db.get(Account, uid)
    assert acct.cash_balance - before == prize["amount"] and (prize["amount"] > 0 or acct.listing_tickets == 1)
    assert reconciliation.reconcile(db).status == "ok"


def test_prediction_wins_pay_with_a_streak_and_losses_do_not(make_user, db, asset):
    u = make_user()
    uid = _uid(db, u)
    r = u.post("/api/predictions", json={"asset_id": asset, "direction": "up"})
    assert r.status_code == 201, r.text
    assert u.post("/api/predictions", json={"asset_id": asset, "direction": "down"}).json()["error"]["code"] == "ALREADY_PREDICTING"
    pid = r.json()["id"]
    a = db.get(MarketAsset, asset)
    now = utcnow()
    # the deadline passes with the price higher: a win (streak 1 → 2,000)
    db.execute(text("UPDATE predictions SET resolve_at = :t WHERE id = :p"), {"t": now - timedelta(seconds=1), "p": pid})
    db.execute(text("INSERT INTO market_bars (asset_id, interval, timestamp, open_price, high_price, low_price, close_price, volume) "
                    "VALUES (:a, '1m', :t, :p, :p, :p, :p, 1)"), {"a": asset, "t": now - timedelta(minutes=1), "p": a.current_price + 100})
    db.commit()
    cash = db.get(Account, uid).cash_balance
    out = u.get("/api/predictions").json()
    assert out["items"][0]["status"] == "won" and out["items"][0]["reward"] == 2_000 and out["streak"] == 1
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash + 2_000
    # second call, same direction, price falls: a loss, nothing paid, streak back to 0
    r = u.post("/api/predictions", json={"asset_id": asset, "direction": "up"})
    pid2 = r.json()["id"]
    db.execute(text("UPDATE predictions SET resolve_at = :t, start_price = :s WHERE id = :p"),
               {"t": now, "s": a.current_price + 500, "p": pid2})
    db.commit()
    out = u.get("/api/predictions").json()
    assert out["items"][0]["status"] == "lost" and out["streak"] == 0 and out["won"] == 1 and out["lost"] == 1
    assert any(n["kind"] == "prediction" for n in u.get("/api/notifications").json())
    assert reconciliation.reconcile(db).status == "ok"
    assert db.get(Prediction, pid).end_price == a.current_price + 100


def test_public_profile_with_theme_bio_and_badges(make_user, db):
    u = make_user()
    u.post("/api/me/nickname", json={"nickname": "프로필왕"})
    assert u.post("/api/me/profile", json={"color": "neon"}).json()["error"]["code"] == "INVALID_COLOR"
    r = u.post("/api/me/profile", json={"color": "violet", "bio": "  장기   투자자  "})
    assert r.json() == {"profile_color": "violet", "bio": "장기 투자자"}
    u.post("/api/fun/roulette/spin")
    p = make_user().get("/api/profiles/프로필왕").json()
    assert p["name"] == "프로필왕" and p["color"] == "violet" and p["bio"] == "장기 투자자"
    assert p["return_pct"] >= -1 and p["tier"] and isinstance(p["badges"], list)
    assert "cash" not in str(p).lower()  # nobody else's cash is shown
    assert make_user().get("/api/profiles/없는사람").status_code == 404
