"""Add asset-class risk profile and approved leverage to strategy_versions.

Additive-and-tolerant migration matching trading/models.py _SQLITE_MIGRATIONS:
nullable columns so legacy strategy versions preserve BTConfig() defaults and
report declared=False until a version explicitly declares its risk policy.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None

_COLUMNS = [
    ("risk_profile", sa.String(32)),
    ("approved_leverage", sa.Float()),
]


def upgrade() -> None:
    bind = op.get_bind()
    if "strategy_versions" not in set(sa.inspect(bind).get_table_names()):
        return
    existing = {c["name"] for c in sa.inspect(bind).get_columns("strategy_versions")}
    for name, ddl in _COLUMNS:
        if name not in existing:
            op.add_column("strategy_versions", sa.Column(name, ddl, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if "strategy_versions" not in set(sa.inspect(bind).get_table_names()):
        return
    existing = {c["name"] for c in sa.inspect(bind).get_columns("strategy_versions")}
    for name, _ in _COLUMNS:
        if name in existing:
            op.drop_column("strategy_versions", name)
