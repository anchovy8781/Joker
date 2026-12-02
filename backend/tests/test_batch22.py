"""주간 시즌 리그와 배당."""

from datetime import datetime, timedelta

from sqlalchemy import select, text

from app.models import Account, MarketAsset, User
from app.security import utcnow
from app.services import reconciliation, season
from tests.conftest import give_shares, list_demo_asset


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def test_season_ranks_traders_by_return_and_pays_the_winners(make_user, db, asset):
    a, b, idle = make_user(), make_user(), make_user()
    ia, ib, ii = _uid(db, a), _uid(db, b), _uid(db, idle)
    season.ensure_snapshots(db)
    db.commit()
    give_shares(db, ia, asset, 50)
    give_shares(db, ib, asset, 50)
    db.get(MarketAsset, asset).current_price = 10_400  # both hold 50 shares, so both are up
    db.commit()
    rows = season.standings(db)
    names = {r["user_id"]: r for r in rows}
    assert names[ia]["traded"] and names[ib]["traded"] and not names[ii]["traded"]
    assert rows[-1]["user_id"] == ii  # players who did not trade rank last and cannot win
    assert a.get("/api/season").json()["me"]["traded"] is True
    assert idle.get("/api/season").json()["me"]["traded"] is False
    # the season ends: the next call settles it
    key = season.season_key(utcnow())
    later = utcnow() + timedelta(days=8)
    cash = db.get(Account, ia).cash_balance + db.get(Account, ib).cash_balance
    assert season.settle_finished(db, later) == [key]
    db.commit()
    assert season.settle_finished(db, later) == []  # paid once
    db.expire_all()
    got = db.get(Account, ia).cash_balance + db.get(Account, ib).cash_balance - cash
    assert got == season.REWARDS[0] + season.REWARDS[1]
    assert db.execute(text("SELECT count(*) FROM season_results WHERE season = :s AND reward > 0"), {"s": key}).scalar() == 2
    assert reconciliation.reconcile(db).status == "ok"


def test_weekly_dividend_pays_holders_of_popular_stocks_once(make_user, db):
    popular = list_demo_asset(db, symbol="DDIV", price=10_000, shares=100_000)
    plain = list_demo_asset(db, symbol="DNOD", price=10_000, shares=100_000)
    db.get(MarketAsset, popular).popularity_score = 30  # 0.2% a week
    db.get(MarketAsset, plain).popularity_score = 10  # no dividend
    u = make_user()
    uid = _uid(db, u)
    give_shares(db, uid, popular, 40)
    give_shares(db, uid, plain, 10)
    db.commit()
    assert season.dividend_bps(db.get(MarketAsset, popular)) == 20 and season.dividend_bps(db.get(MarketAsset, plain)) == 0
    cash = db.get(Account, uid).cash_balance
    assert season.pay_dividends(db) == 1
    db.commit()
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash + int(40 * 10_000 * 20 / 10_000)  # 800
    assert season.pay_dividends(db) == 0  # once a week
    d = u.get("/api/dividends").json()
    assert d["total"] == 800 and d["yields"][str(popular)] == 0.2 and d["yields"][str(plain)] == 0.0
    assert any(n["kind"] == "dividend" for n in u.get("/api/notifications").json())
    assert reconciliation.reconcile(db).status == "ok"


def test_season_span_is_monday_to_monday_in_korea():
    from zoneinfo import ZoneInfo

    wed = datetime(2026, 12, 2, 12, 0, tzinfo=ZoneInfo("Asia/Seoul"))
    start, end = season.season_span(wed)
    assert start == datetime(2026, 11, 30, 0, 0, tzinfo=ZoneInfo("Asia/Seoul")) and end - start == timedelta(days=7)
    assert season.season_key(wed) == "2026W49"


def test_regenerate_all_books_rebuilds_and_flags_unhealthy(db, asset):
    from app.services import listing

    n = listing.regenerate_all_books(db)
    assert n >= 0
    # whatever is flagged unhealthy gets fixed by a regeneration pass
    ids = listing.unhealthy_books(db)
    assert isinstance(ids, list)
    assert listing.regenerate_all_books(db, only_unhealthy=True) == len(ids)
