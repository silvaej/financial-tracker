"""track sent transfers and the map's account order

Revision ID: e5f6a7b8c9d1
Revises: d4e5f6a7b8c0
Create Date: 2026-12-29

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d1"
down_revision: str | Sequence[str] | None = "d4e5f6a7b8c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Server defaults, so code from before this revision can still insert rows.
    for table, column in (
        ("transfers", "sent"),
        ("transfers", "top_up"),
        ("goal_contributions", "sent"),
    ):
        op.add_column(
            table, sa.Column(column, sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.add_column("channel_placements", sa.Column("sort_order", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("channel_placements", "sort_order")
    op.drop_column("goal_contributions", "sent")
    op.drop_column("transfers", "top_up")
    op.drop_column("transfers", "sent")
