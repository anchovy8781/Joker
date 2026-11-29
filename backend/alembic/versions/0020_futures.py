"""선물거래: cash-settled perpetual futures on listed stocks (services/futures.py).

Revision ID: 0020
Revises: 0019
"""
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

TYPES = ("'signup_grant','trade_buy','trade_sell','trade_fee','admin_adjustment','correction','mission_reward',"
         "'donation_sent','donation_received','admin_grant','listing_fee','listing_fee_refund','system_funding',"
         "'product_buy','product_sell'")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS futures_positions (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id),
            asset_id bigint NOT NULL REFERENCES market_assets(id),
            side varchar(5) NOT NULL CHECK (side IN ('long', 'short')),
            qty bigint NOT NULL CHECK (qty > 0),
            leverage int NOT NULL CHECK (leverage BETWEEN 1 AND 10),
            entry_price bigint NOT NULL,
            margin bigint NOT NULL CHECK (margin > 0),
            status varchar(10) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'liquidated')),
            exit_price bigint,
            pnl bigint,
            opened_at timestamptz NOT NULL DEFAULT now(),
            closed_at timestamptz
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_futures_open ON futures_positions (status, asset_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_futures_user ON futures_positions (user_id, id DESC)")
    op.execute("ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ck_ledger_entry_type")
    op.execute(f"ALTER TABLE ledger_entries ADD CONSTRAINT ck_ledger_entry_type CHECK (entry_type IN ({TYPES},'futures_margin','futures_settle'))")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS futures_positions")
