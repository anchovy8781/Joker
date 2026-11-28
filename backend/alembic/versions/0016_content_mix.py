"""Shorts vs long-form: the mix of a channel's recent uploads (services/youtube.py).

Revision ID: 0016
Revises: 0015
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE channels ADD COLUMN IF NOT EXISTS content_mix jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE channels DROP COLUMN IF EXISTS content_mix")
