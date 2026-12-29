"""keep the cash flow card positions the user saved

Revision ID: d4e5f6a7b8c0
Revises: c3d4e5f6a7b9
Create Date: 2026-12-29 00:00:01.000000

`saved_by_user` marks a position a canvas Save stored as sent, so the browser
never nudges that card. `expense_x`/`expense_y` hold where a channel's
Expenses card was dragged to. Additive and nullable; existing rows stay NULL.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c0"
down_revision: Union[str, None] = "c3d4e5f6a7b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("channel_placements", sa.Column("saved_by_user", sa.Boolean(), nullable=True))
    op.add_column("channel_placements", sa.Column("expense_x", sa.Float(), nullable=True))
    op.add_column("channel_placements", sa.Column("expense_y", sa.Float(), nullable=True))
    op.add_column("goal_placements", sa.Column("saved_by_user", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("goal_placements", "saved_by_user")
    op.drop_column("channel_placements", "expense_y")
    op.drop_column("channel_placements", "expense_x")
    op.drop_column("channel_placements", "saved_by_user")
