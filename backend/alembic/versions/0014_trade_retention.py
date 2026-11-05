"""Retention for the bot heartbeat's trades, so the free database never fills up again.

The bots trade every few seconds on every stock; within two weeks their trades, ledger rows
and orders filled the free database (DiskFull, 2026-10-31). Trades between bots and the
market maker older than a day are now archived (services/retention.py): their ledger rows
are folded into one summary row per account and entry type (balances and the economy totals
stay exact), per-day per-account volumes go to trade_archive_daily (for the 수급 table), and
the raw rows are deleted. Players' trades are never archived.

The append-only trigger still blocks every UPDATE and every other DELETE: a DELETE passes
only inside a transaction that set yex.archiving = 'on' (only the archiver does).

Revision ID: 0014
Revises: 0013
"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS trade_archive_daily (
            asset_id bigint NOT NULL REFERENCES market_assets(id),
            day date NOT NULL,
            user_id bigint NOT NULL REFERENCES users(id),
            buy_qty bigint NOT NULL DEFAULT 0,
            sell_qty bigint NOT NULL DEFAULT 0,
            buy_value bigint NOT NULL DEFAULT 0,
            sell_value bigint NOT NULL DEFAULT 0,
            trades bigint NOT NULL DEFAULT 0,
            PRIMARY KEY (asset_id, day, user_id)
        )""")
    op.execute("""
        CREATE OR REPLACE FUNCTION yex_forbid_mutation() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND TG_TABLE_NAME IN ('trades', 'ledger_entries')
               AND current_setting('yex.archiving', true) = 'on' THEN
                RETURN OLD;  -- the retention archiver (services/retention.py)
            END IF;
            RAISE EXCEPTION 'table % is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql;""")


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION yex_forbid_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'table % is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql;""")
    op.execute("DROP TABLE IF EXISTS trade_archive_daily")
