"""프로필: a color theme and a one-line bio on the public profile.

Revision ID: 0019
Revises: 0018
"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_color varchar(16)")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio varchar(80)")


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS bio")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS profile_color")
