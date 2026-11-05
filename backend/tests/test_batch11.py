"""Retention: old bot-vs-bot trades are archived without breaking a single balance."""

import random as _r
from datetime import timedelta

from sqlalchemy import func, select, text

from app.db import get_engine
from app.models import Account, LedgerEntry, Trade, User
from app.security import utcnow
from app.services import bots, reconciliation, retention


def _totals(db):
    return {r[0]: int(r[1]) for r in db.execute(
        select(LedgerEntry.entry_type, func.sum(LedgerEntry.amount)).group_by(LedgerEntry.entry_type)).all()}


def test_archiving_keeps_balances_flows_and_player_trades(make_user, db, asset):
    from tests.conftest import give_shares

    u = make_user()
    uid = db.execute(select(User.id).where(User.username == u.username)).scalar_one()
    give_shares(db, uid, asset, 5)  # a player's trade: never archived
    bots.ensure_bots(db)
    db.commit()
    t0 = utcnow() - timedelta(days=2)
    for i in range(30):
        bots.tape_tick(db, [asset], now=t0 + timedelta(seconds=4 * i), rng=_r.Random(i))
    db.execute(text("ALTER TABLE trades DISABLE TRIGGER trg_trades_append_only"))  # test only: age the trades
    db.execute(text("UPDATE trades SET executed_at = executed_at - interval '2 days' WHERE buyer_id <> :u"), {"u": uid})
    db.execute(text("ALTER TABLE trades ENABLE TRIGGER trg_trades_append_only"))
    db.execute(text("UPDATE orders SET updated_at = updated_at - interval '2 days' WHERE user_id <> :u"), {"u": uid})
    db.commit()
    before_flows = make_user().get(f"/api/assets/{asset}/flows?days=5").json()["total"]
    balances = dict(db.execute(select(Account.user_id, Account.cash_balance)).all())
    totals = _totals(db)
    n_before = db.execute(select(func.count(Trade.id))).scalar_one()
    out = retention.run(db)
    assert out["trades"] > 0 and out["orders"] > 0
    db.expire_all()
    assert db.execute(select(func.count(Trade.id))).scalar_one() == n_before - out["trades"]
    assert db.execute(select(func.count(Trade.id)).where(Trade.buyer_id == uid)).scalar_one() == 1
    assert dict(db.execute(select(Account.user_id, Account.cash_balance)).all()) == balances
    assert _totals(db) == totals
    assert make_user().get(f"/api/assets/{asset}/flows?days=5").json()["total"] == before_flows
    assert reconciliation.reconcile(db).status == "ok"
    # the append-only rule still holds outside the archiver
    import pytest
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError):
        db.execute(text("DELETE FROM trades WHERE buyer_id = :u"), {"u": uid})
    db.rollback()
    # nothing left to do: a second pass is a no-op
    assert retention.run(db)["trades"] == 0


def test_rescue_vacuums(db, asset):
    out = retention.rescue(get_engine(), full_over_bytes=0)
    assert out["vacuum_full"] and out["bytes_after"] > 0
