"""무명 채널 특별승인, 승인 후 신청자 직접 상장.

Revision ID: 0022
Revises: 0021
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE channels DROP CONSTRAINT IF EXISTS ck_channels_listing")
    op.execute("ALTER TABLE channels ADD CONSTRAINT ck_channels_listing CHECK "
               "(listing_status IN ('pending','approved','listed','rejected','delisted'))")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS special_request boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS special_reason varchar(500)")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS special_approved boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS approved_by bigint REFERENCES users(id)")
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS approved_at timestamptz")


def downgrade() -> None:
    for c in ("approved_at", "approved_by", "special_approved", "special_reason", "special_request"):
        op.execute(f"ALTER TABLE channels DROP COLUMN IF EXISTS {c}")
    op.execute("ALTER TABLE channels DROP CONSTRAINT IF EXISTS ck_channels_listing")
    op.execute("ALTER TABLE channels ADD CONSTRAINT ck_channels_listing CHECK "
               "(listing_status IN ('pending','listed','rejected','delisted'))")
