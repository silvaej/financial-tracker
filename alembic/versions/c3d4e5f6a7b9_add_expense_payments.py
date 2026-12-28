"""add expense_payments, one row per expense per month marked paid

Revision ID: c3d4e5f6a7b9
Revises: b2c3d4e5f6a8
Create Date: 2026-12-29 00:00:00.000000

`expenses.paid_year`/`paid_month` hold only the latest month a bill was marked
paid, so the Calendar couldn't show earlier ones. Each marked month is now a
row here. The backfill carries over that latest month; anything before it was
overwritten and can't be recovered.

Additive only. The old columns stay, still written and still what decides
"paid this month", so code from before this revision keeps working during a
deploy. The FKs cascade for the same reason: that code doesn't know to delete
these rows before an expense or a user.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b9"
down_revision: Union[str, None] = "b2c3d4e5f6a8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "expense_payments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("expense_id", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["expense_id"], ["expenses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("expense_id", "year", "month"),
    )
    op.execute(
        "INSERT INTO expense_payments (user_id, expense_id, year, month) "
        "SELECT user_id, id, paid_year, paid_month FROM expenses "
        "WHERE paid_year IS NOT NULL AND paid_month IS NOT NULL"
    )


def downgrade() -> None:
    # paid_year/paid_month were never dropped, so "paid this month" survives.
    op.drop_table("expense_payments")
