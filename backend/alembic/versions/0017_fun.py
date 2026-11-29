"""닉네임, 주가 예측 게임, 출석 룰렛.

Revision ID: 0017
Revises: 0016
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS nickname varchar(16)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_users_nickname ON users (lower(nickname)) WHERE nickname IS NOT NULL")
    op.execute("""
        CREATE TABLE IF NOT EXISTS predictions (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id),
            asset_id bigint NOT NULL REFERENCES market_assets(id),
            direction varchar(4) NOT NULL CHECK (direction IN ('up', 'down')),
            start_price bigint NOT NULL,
            end_price bigint,
            status varchar(8) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'won', 'lost', 'draw')),
            reward bigint NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            resolve_at timestamptz NOT NULL,
            resolved_at timestamptz
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_predictions_user ON predictions (user_id, id DESC)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_predictions_due ON predictions (status, resolve_at)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS roulette_spins (
            user_id bigint NOT NULL REFERENCES users(id),
            day date NOT NULL,
            prize varchar(16) NOT NULL,
            amount bigint NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, day)
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS roulette_spins")
    op.execute("DROP TABLE IF EXISTS predictions")
    op.execute("DROP INDEX IF EXISTS uq_users_nickname")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS nickname")
