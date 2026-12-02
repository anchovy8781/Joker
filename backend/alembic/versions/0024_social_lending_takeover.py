"""배당락, 대차/공매도, 친구·DM, 채널 인수 경매, 장르 지수.

Revision ID: 0024
Revises: 0023
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

TYPES = ("'signup_grant','trade_buy','trade_sell','trade_fee','admin_adjustment','correction','mission_reward',"
         "'donation_sent','donation_received','admin_grant','listing_fee','listing_fee_refund','system_funding',"
         "'product_buy','product_sell','futures_margin','futures_settle','option_premium','option_payout',"
         "'swap_margin','swap_settle','product_distribution','dividend'")
NEW = "'lending_fee','lending_settle','takeover_pay','takeover_receive'"


def upgrade() -> None:
    op.execute("""CREATE TABLE IF NOT EXISTS dividend_declarations (
        week varchar(10) NOT NULL, asset_id bigint NOT NULL REFERENCES market_assets(id),
        per_share bigint NOT NULL, bps int NOT NULL, ex_at timestamptz NOT NULL,
        ex_done boolean NOT NULL DEFAULT false, paid boolean NOT NULL DEFAULT false,
        PRIMARY KEY (week, asset_id))""")
    op.execute("""CREATE TABLE IF NOT EXISTS dividend_snapshots (
        week varchar(10) NOT NULL, asset_id bigint NOT NULL, user_id bigint NOT NULL, quantity bigint NOT NULL,
        PRIMARY KEY (week, asset_id, user_id))""")
    op.execute("""CREATE TABLE IF NOT EXISTS share_loans (
        id bigserial PRIMARY KEY, user_id bigint NOT NULL REFERENCES users(id),
        asset_id bigint NOT NULL REFERENCES market_assets(id), quantity bigint NOT NULL CHECK (quantity > 0),
        open_price bigint NOT NULL, collateral bigint NOT NULL, opened_at timestamptz NOT NULL DEFAULT now(),
        fee_through timestamptz NOT NULL DEFAULT now(), status varchar(12) NOT NULL DEFAULT 'open',
        closed_at timestamptz, close_price bigint, in_kind boolean NOT NULL DEFAULT false)""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_share_loans_open ON share_loans (asset_id) WHERE status = 'open'")
    op.execute("CREATE INDEX IF NOT EXISTS ix_share_loans_user ON share_loans (user_id, status)")
    op.execute("""CREATE TABLE IF NOT EXISTS friendships (
        user_id bigint NOT NULL REFERENCES users(id), friend_id bigint NOT NULL REFERENCES users(id),
        status varchar(10) NOT NULL DEFAULT 'pending', created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, friend_id), CHECK (user_id <> friend_id))""")
    op.execute("""CREATE TABLE IF NOT EXISTS dm_messages (
        id bigserial PRIMARY KEY, sender_id bigint NOT NULL REFERENCES users(id),
        recipient_id bigint NOT NULL REFERENCES users(id), body varchar(500) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), read_at timestamptz)""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_dm_pair ON dm_messages (sender_id, recipient_id, id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_dm_inbox ON dm_messages (recipient_id, read_at)")
    op.execute("""CREATE TABLE IF NOT EXISTS takeover_auctions (
        id bigserial PRIMARY KEY, asset_id bigint NOT NULL REFERENCES market_assets(id),
        seller_id bigint REFERENCES users(id), min_bid bigint NOT NULL, highest_bid bigint,
        highest_bidder bigint REFERENCES users(id), bids int NOT NULL DEFAULT 0,
        ends_at timestamptz NOT NULL, status varchar(10) NOT NULL DEFAULT 'open',
        created_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz)""")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_takeover_open ON takeover_auctions (asset_id) WHERE status = 'open'")
    op.execute("""CREATE TABLE IF NOT EXISTS genre_index_state (
        genre varchar(32) PRIMARY KEY, divisor numeric NOT NULL, last_value numeric NOT NULL, members text NOT NULL)""")
    op.execute("""CREATE TABLE IF NOT EXISTS genre_index_points (
        genre varchar(32) NOT NULL, ts timestamptz NOT NULL, value numeric NOT NULL, PRIMARY KEY (genre, ts))""")
    op.execute("ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ck_ledger_entry_type")
    op.execute(f"ALTER TABLE ledger_entries ADD CONSTRAINT ck_ledger_entry_type CHECK (entry_type IN ({TYPES},{NEW}))")


def downgrade() -> None:
    for t in ("genre_index_points", "genre_index_state", "takeover_auctions", "dm_messages", "friendships",
              "share_loans", "dividend_snapshots", "dividend_declarations"):
        op.execute(f"DROP TABLE IF EXISTS {t}")
