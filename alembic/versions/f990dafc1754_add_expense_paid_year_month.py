"""replace Expense.paid with paid_year/paid_month

Revision ID: f990dafc1754
Revises: dfdbbcc171e7
Create Date: 2026-12-23 00:00:00.000000

#236: `expenses.paid` was a plain boolean with no month concept, so marking
a bill paid never expired -- the user had to remember to manually uncheck it
at the start of every new month. Replaced with two nullable columns,
`paid_year`/`paid_month`, set together when marking paid (to whatever real
calendar (year, month) it was marked in) and cleared together when unmarked;
see crud.expense_is_paid/crud.set_expense_paid. An expense now reads as
paid only when these match *today's* real (year, month), so the marker
auto-expires at the next month boundary with no reset action required.

No backfill: there's no month a pre-migration `paid=True` row was actually
marked paid *in* to carry forward, so every existing row -- paid or not --
maps to `paid_year`/`paid_month` both NULL, i.e. "not paid for the current
month". That's the correct, safe default on both sides: a previously-unpaid
row (`paid=False`) staying unpaid is obviously right, and a previously-paid
row (`paid=True`) reverting to "not paid this month" is also right, since
with no month info there's no way to tell whether that `True` was even still
valid for the current month (it was set at some unknown point in the past,
possibly a prior month already) -- forcing a fresh, explicit re-check is
the only honest outcome. Real column names confirmed against a live
Postgres instance via `psql` (`\\d expenses`), not assumed.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f990dafc1754"
down_revision: Union[str, None] = "dfdbbcc171e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("expenses", sa.Column("paid_year", sa.Integer(), nullable=True))
    op.add_column("expenses", sa.Column("paid_month", sa.Integer(), nullable=True))
    op.drop_column("expenses", "paid")


def downgrade() -> None:
    op.add_column(
        "expenses",
        sa.Column("paid", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.drop_column("expenses", "paid_month")
    op.drop_column("expenses", "paid_year")
