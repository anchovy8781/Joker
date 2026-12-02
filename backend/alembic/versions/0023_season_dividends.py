"""주간 시즌 리그와 배당.

Revision ID: 0023
Revises: 0022
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

TYPES = ("'signup_grant','trade_buy','trade_sell','trade_fee','admin_adjustment','correction','mission_reward',"
         "'donation_sent','donation_received','admin_grant','listing_fee','listing_fee_refund','system_funding',"
         "'product_buy','product_sell','futures_margin','futures_settle','option_premium','option_payout',"
         "'swap_margin','swap_settle','product_distribution'")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS season_snapshots (
            season varchar(10) NOT NULL,
            user_id bigint NOT NULL REFERENCES users(id),
            start_equity bigint NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (season, user_id)
        )""")
    op.execute("""
        CREATE TABLE IF NOT EXISTS season_results (
            season varchar(10) NOT NULL,
            user_id bigint NOT NULL REFERENCES users(id),
            rank int NOT NULL,
            return_bps int NOT NULL,
            reward bigint NOT NULL DEFAULT 0,
            PRIMARY KEY (season, user_id)
        )""")
    op.execute("ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ck_ledger_entry_type")
    op.execute(f"ALTER TABLE ledger_entries ADD CONSTRAINT ck_ledger_entry_type CHECK (entry_type IN ({TYPES},'dividend'))")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS season_results")
    op.execute("DROP TABLE IF EXISTS season_snapshots")
