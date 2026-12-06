"""Preserve paper trade exit reason and protective levels."""

import sqlalchemy as sa
from alembic import op

revision = "a4c5e6f7b8d9"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None

_FIELDS = {"exit_reason": sa.String(24), "stop_loss_at_exit": sa.Float(), "take_profit_at_exit": sa.Float()}


def _existing() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns("trades")} if inspector.has_table("trades") else set()


def upgrade() -> None:
    existing = _existing()
    if existing:
        for name, type_ in _FIELDS.items():
            if name not in existing:
                op.add_column("trades", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for name in _existing().intersection(_FIELDS):
        op.drop_column("trades", name)
