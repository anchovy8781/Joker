"""금융상품: index products (ETF) created automatically when their criteria are met.

Revision ID: 0018
Revises: 0017
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

TYPES = ("'signup_grant','trade_buy','trade_sell','trade_fee','admin_adjustment','correction','mission_reward',"
         "'donation_sent','donation_received','admin_grant','listing_fee','listing_fee_refund','system_funding'")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id bigserial PRIMARY KEY,
            code varchar(32) NOT NULL UNIQUE,
            name varchar(64) NOT NULL,
            kind varchar(16) NOT NULL,
            description varchar(300) NOT NULL,
            basket jsonb NOT NULL,
            base_nav bigint NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("""
        CREATE TABLE IF NOT EXISTS product_positions (
            user_id bigint NOT NULL REFERENCES users(id),
            product_id bigint NOT NULL REFERENCES products(id),
            units bigint NOT NULL DEFAULT 0 CHECK (units >= 0),
            cost bigint NOT NULL DEFAULT 0,
            realized_pnl bigint NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, product_id)
        )""")
    op.execute("ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ck_ledger_entry_type")
    op.execute(f"ALTER TABLE ledger_entries ADD CONSTRAINT ck_ledger_entry_type CHECK (entry_type IN ({TYPES},'product_buy','product_sell'))")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS product_positions")
    op.execute("DROP TABLE IF EXISTS products")
