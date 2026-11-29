"""ETN, 커버드콜, 원자재 (products with a state), 옵션, 스왑.

Revision ID: 0021
Revises: 0020
"""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

TYPES = ("'signup_grant','trade_buy','trade_sell','trade_fee','admin_adjustment','correction','mission_reward',"
         "'donation_sent','donation_received','admin_grant','listing_fee','listing_fee_refund','system_funding',"
         "'product_buy','product_sell','futures_margin','futures_settle'")


def upgrade() -> None:
    op.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS state jsonb")
    op.execute("""
        CREATE TABLE IF NOT EXISTS product_bars (
            product_id bigint NOT NULL REFERENCES products(id),
            ts timestamptz NOT NULL,
            open bigint NOT NULL, high bigint NOT NULL, low bigint NOT NULL, close bigint NOT NULL,
            PRIMARY KEY (product_id, ts)
        )""")
    op.execute("""
        CREATE TABLE IF NOT EXISTS option_positions (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id),
            asset_id bigint NOT NULL REFERENCES market_assets(id),
            kind varchar(4) NOT NULL CHECK (kind IN ('call', 'put')),
            strike bigint NOT NULL,
            expiry timestamptz NOT NULL,
            contracts int NOT NULL CHECK (contracts > 0),
            premium_paid bigint NOT NULL,
            status varchar(8) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'expired')),
            payout bigint,
            opened_at timestamptz NOT NULL DEFAULT now(),
            closed_at timestamptz
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_options_open ON option_positions (status, expiry)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_options_user ON option_positions (user_id, id DESC)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS swap_positions (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id),
            receive_asset_id bigint NOT NULL REFERENCES market_assets(id),
            pay_asset_id bigint REFERENCES market_assets(id),
            fixed_rate_bps int,
            notional bigint NOT NULL CHECK (notional > 0),
            receive_entry bigint NOT NULL,
            pay_entry bigint,
            margin bigint NOT NULL,
            status varchar(10) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'liquidated')),
            pnl bigint,
            opened_at timestamptz NOT NULL DEFAULT now(),
            closed_at timestamptz
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_swaps_open ON swap_positions (status)")
    op.execute("ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ck_ledger_entry_type")
    op.execute(f"ALTER TABLE ledger_entries ADD CONSTRAINT ck_ledger_entry_type CHECK (entry_type IN ({TYPES},"
               "'option_premium','option_payout','swap_margin','swap_settle','product_distribution'))")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS swap_positions")
    op.execute("DROP TABLE IF EXISTS option_positions")
    op.execute("DROP TABLE IF EXISTS product_bars")
    op.execute("ALTER TABLE products DROP COLUMN IF EXISTS state")
