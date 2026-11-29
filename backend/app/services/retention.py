"""Keep the free database small: archive the bot heartbeat's old trades and prune churn.

The heartbeat makes tens of thousands of bot-vs-market-maker trades a day, each with a taker
order and 2-4 ledger rows, plus a new market-maker ladder on every requote. Kept forever,
that filled the free database in about two weeks. Every run:
  * trades older than trade_retention_hours whose buyer and seller are both bots or the
    market maker are archived — per-day per-account volumes go to trade_archive_daily, their
    ledger rows are folded into one row per account and entry type (reference_type
    'trade_archive'), then the raw trades and ledger rows are deleted. Every balance, every
    entry-type total and the trade-cash zero sum stay exactly as they were; players' trades
    are never touched;
  * finished bot / market-maker orders that no remaining trade points to are deleted;
  * minute bars older than bar_1m_retention_days, finished jobs and pg_cron's run log are pruned.
`rescue` additionally reclaims the disk space (VACUUM FULL) when the database is large.
"""

import logging
import time
import uuid
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.security import utcnow

log = logging.getLogger("yex.retention")
BATCH = 5_000
BOTS = "('bot', 'system')"


def _archive_batch(db: Session, cutoff) -> int:
    ids = db.execute(text(
        f"SELECT t.id FROM trades t JOIN users b ON b.id = t.buyer_id JOIN users s ON s.id = t.seller_id "
        f"WHERE t.executed_at < :c AND b.role IN {BOTS} AND s.role IN {BOTS} ORDER BY t.id LIMIT :n"),
        {"c": cutoff, "n": BATCH}).scalars().all()
    if not ids:
        return 0
    refs = [str(i) for i in ids]
    db.execute(text("SELECT set_config('yex.archiving', 'on', true)"))  # this transaction only
    db.execute(text("""
        INSERT INTO trade_archive_daily (asset_id, day, user_id, buy_qty, sell_qty, buy_value, sell_value, trades)
        SELECT asset_id, d, uid, sum(bq), sum(sq), sum(bv), sum(sv), count(*) FROM (
            SELECT asset_id, (executed_at AT TIME ZONE 'Asia/Seoul')::date d, buyer_id uid,
                   quantity bq, 0 sq, quantity * execution_price bv, 0 sv FROM trades WHERE id = ANY(:ids)
            UNION ALL
            SELECT asset_id, (executed_at AT TIME ZONE 'Asia/Seoul')::date, seller_id,
                   0, quantity, 0, quantity * execution_price FROM trades WHERE id = ANY(:ids)) x
        GROUP BY asset_id, d, uid
        ON CONFLICT (asset_id, day, user_id) DO UPDATE SET
            buy_qty = trade_archive_daily.buy_qty + EXCLUDED.buy_qty,
            sell_qty = trade_archive_daily.sell_qty + EXCLUDED.sell_qty,
            buy_value = trade_archive_daily.buy_value + EXCLUDED.buy_value,
            sell_value = trade_archive_daily.sell_value + EXCLUDED.sell_value,
            trades = trade_archive_daily.trades + EXCLUDED.trades"""), {"ids": ids})
    tag = uuid.uuid4().hex[:16]
    db.execute(text("""
        INSERT INTO ledger_entries (transaction_id, user_id, entry_type, amount, currency, balance_after,
                                    reference_type, reference_id, memo)
        SELECT gen_random_uuid(), l.user_id, l.entry_type, sum(l.amount), 'CRD', a.cash_balance,
               'trade_archive', :tag, 'archived ' || count(*) || ' heartbeat trade rows'
        FROM ledger_entries l JOIN accounts a ON a.user_id = l.user_id
        WHERE l.reference_type = 'trade' AND l.reference_id = ANY(:refs)
        GROUP BY l.user_id, l.entry_type, a.cash_balance HAVING sum(l.amount) <> 0"""), {"tag": tag, "refs": refs})
    db.execute(text("DELETE FROM ledger_entries WHERE reference_type = 'trade' AND reference_id = ANY(:refs)"),
               {"refs": refs})
    db.execute(text("DELETE FROM trades WHERE id = ANY(:ids)"), {"ids": ids})
    return len(ids)


def _prune_orders(db: Session, cutoff) -> int:
    return db.execute(text(f"""
        DELETE FROM orders WHERE id IN (
            SELECT o.id FROM orders o JOIN users u ON u.id = o.user_id
            WHERE u.role IN {BOTS} AND o.status IN ('filled', 'canceled', 'rejected') AND o.updated_at < :c
              AND NOT EXISTS (SELECT 1 FROM trades t WHERE t.buy_order_id = o.id)
              AND NOT EXISTS (SELECT 1 FROM trades t WHERE t.sell_order_id = o.id)
              AND NOT EXISTS (SELECT 1 FROM auto_orders x WHERE x.order_id = o.id)
            LIMIT :n)"""), {"c": cutoff, "n": BATCH * 4}).rowcount


def run(db: Session, budget_seconds: float = 20.0) -> dict:
    """One retention pass within a time budget (the rest continues next time)."""
    s = get_settings()
    now = utcnow()
    started = time.monotonic()
    out = {"trades": 0, "orders": 0, "bars": 0, "jobs": 0}
    db.execute(text("SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE"))
    db.commit()
    cutoff = now - timedelta(hours=s.trade_retention_hours)
    while time.monotonic() - started < budget_seconds:
        n = _archive_batch(db, cutoff)
        db.commit()
        out["trades"] += n
        if n < BATCH:
            break
    while time.monotonic() - started < budget_seconds:
        n = _prune_orders(db, cutoff)
        db.commit()
        out["orders"] += n
        if n < BATCH * 4:
            break
    out["bars"] = db.execute(text("DELETE FROM market_bars WHERE interval = '1m' AND timestamp < :c"),
                             {"c": now - timedelta(days=s.bar_1m_retention_days)}).rowcount
    db.execute(text("DELETE FROM rate_limits WHERE window_start < :c"), {"c": now - timedelta(days=1)})
    db.execute(text("DELETE FROM product_bars WHERE ts < :c"), {"c": now - timedelta(days=s.bar_1m_retention_days)})
    out["jobs"] = db.execute(text("DELETE FROM jobs WHERE status IN ('succeeded', 'failed') AND finished_at < :c"),
                             {"c": now - timedelta(days=3)}).rowcount
    db.commit()
    try:  # Supabase's pg_cron keeps a row per run (every minute): keep a day of it
        with db.begin_nested():
            db.execute(text("DELETE FROM cron.job_run_details WHERE end_time < now() - interval '1 day'"))
        db.commit()
    except Exception:
        db.rollback()
    out["seconds"] = round(time.monotonic() - started, 1)
    if out["trades"] or out["orders"]:
        log.info("retention %s", out)
    return out


def database_bytes(db: Session) -> int:
    return int(db.execute(text("SELECT pg_database_size(current_database())")).scalar_one())


def rescue(engine, full_over_bytes: int = 300 * 1024 * 1024) -> dict:
    """Startup: archive everything due, then give the space back to the disk. VACUUM FULL
    rewrites a table under an exclusive lock, so it only runs when the database is large."""
    from app.db import session_factory

    db = session_factory()()
    try:
        before = database_bytes(db)
        total: dict = {"trades": 0, "orders": 0}
        for _ in range(200):
            r = run(db, budget_seconds=30.0)
            total["trades"] += r["trades"]
            total["orders"] += r["orders"]
            if not r["trades"] and not r["orders"]:
                break
    finally:
        db.close()
    tables = ("orders", "trades", "ledger_entries", "market_bars", "jobs")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE")
        full = before > full_over_bytes
        for t in tables:
            try:
                conn.exec_driver_sql(f"VACUUM {'FULL ' if full else ''}{t}")
            except Exception as exc:  # e.g. not enough room to rewrite it: plain VACUUM still frees pages
                log.warning("vacuum %s: %s", t, exc)
                if full:
                    conn.exec_driver_sql(f"VACUUM {t}")
        after = int(conn.exec_driver_sql("SELECT pg_database_size(current_database())").scalar_one())
    return {**total, "bytes_before": before, "bytes_after": after, "vacuum_full": full}
