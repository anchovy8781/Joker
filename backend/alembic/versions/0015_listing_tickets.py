"""상장요청권: tickets an administrator grants; one ticket = one listing request without the
fee, any time of day and past the daily cap. Refunded if the request is rejected.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS listing_tickets integer NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT IF EXISTS ck_accounts_tickets_nonneg")
    op.execute("ALTER TABLE accounts ADD CONSTRAINT ck_accounts_tickets_nonneg CHECK (listing_tickets >= 0)")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS listing_ticket_used boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE channels DROP COLUMN IF EXISTS listing_ticket_used")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT IF EXISTS ck_accounts_tickets_nonneg")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS listing_tickets")
