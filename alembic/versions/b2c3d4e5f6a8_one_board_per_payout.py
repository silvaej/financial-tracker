"""one Cash Flow board per payout, with a payout on every expense

Revision ID: b2c3d4e5f6a8
Revises: a1b2c3d4e5f6
Create Date: 2026-12-24 00:00:00.000000

#271: OneTimeExpense/Transfer/GoalContribution/ChannelPlacement/GoalPlacement
move off `cash_flow_month_id` onto `payout_id` (one board = one Payout),
Expense gains `payout_template_id`, and cash_flow_months is dropped.

Where existing rows go, per user:
- recurring expenses: the lowest payout_day template;
- one-time expenses: the latest Payout dated on or before the expense date,
  else the earliest board of its month;
- transfers, goal contributions, placements: the earliest board of their month.

Every channel's month-end balance stays the same, with one exception that
follows from the one-time rule: an expense dated before its month's first
payout moves to the previous board, so that earlier month ends lower by that
amount (every month from the expense's own onwards is unchanged).

To keep the balances:
- Payouts in a month that had no CashFlowMonth, earlier than the user's last
  one, are deleted (the old balance chain skipped them);
- a CashFlowMonth with no Payout gets boards, if it has rows or the user has
  recurring expenses (those were deducted in every CashFlowMonth): from the
  current month on, one per template with its real income; in a past month, a
  single zero-income one;
- a user with rows but no payout template gets a zero-income "1st" one.

downgrade() is lossy: which board a row was on collapses back to its month
(duplicate node placements keep the lowest id), the payout on each expense is
forgotten, and the templates/payouts created or deleted above stay that way.
"""

import calendar
from datetime import date
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a8"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MONTH_TABLES = (
    "one_time_expenses",
    "transfers",
    "goal_contributions",
    "channel_placements",
    "goal_placements",
)
# {table: the other column of its per-board unique constraint}
_UNIQUE_WITH = {"channel_placements": "channel_id", "goal_placements": "goal_id"}


def _rows(sql: str, **params: Any) -> list[Any]:
    return list(op.get_bind().execute(sa.text(sql), params).fetchall())


def _run(sql: str, **params: Any) -> None:
    op.get_bind().execute(sa.text(sql), params)


def _insert(sql: str, **params: Any) -> int:
    return int(op.get_bind().execute(sa.text(sql + " RETURNING id"), params).scalar_one())


def _migrate_user(user_id: int | None, today: date) -> bool:
    """Moves one user's rows onto boards. Returns whether they had any."""
    owned = "user_id IS NOT DISTINCT FROM :user_id"
    expense_count = _rows(f"SELECT count(*) FROM expenses WHERE {owned}", user_id=user_id)[0][0]
    # {table: [(row id, (year, month))]}. A row's month is its CashFlowMonth's,
    # which for leftover ownerless rows can be someone else's month; the row
    # still goes on its own owner's board.
    month_rows = {
        table: [
            (row_id, (year, month))
            for row_id, year, month in _rows(
                f"SELECT r.id, m.year, m.month FROM {table} r "
                "JOIN cash_flow_months m ON m.id = r.cash_flow_month_id "
                "WHERE r.user_id IS NOT DISTINCT FROM :user_id",
                user_id=user_id,
            )
        ]
        for table in _MONTH_TABLES
    }
    has_rows = bool(expense_count) or any(month_rows.values())
    own_months = {
        (year, month)
        for year, month in _rows(
            f"SELECT year, month FROM cash_flow_months WHERE {owned}", user_id=user_id
        )
    }

    templates_sql = (
        "SELECT id, payout_day, receiving_channel_id, income_amount FROM payout_templates "
        f"WHERE {owned} ORDER BY payout_day, id"
    )
    templates = _rows(templates_sql, user_id=user_id)
    if not templates and has_rows:
        _insert(
            "INSERT INTO payout_templates (user_id, income_amount, payout_day) "
            "VALUES (:user_id, 0, 1)",
            user_id=user_id,
        )
        templates = _rows(templates_sql, user_id=user_id)
    if not templates:
        # Nothing to anchor to, and (per above) nothing to move either.
        return False
    first_template_id = templates[0][0]

    if own_months:
        last = max(own_months)
        for payout_id, on_date in _rows(
            f"SELECT id, date FROM payouts WHERE {owned}", user_id=user_id
        ):
            key = (on_date.year, on_date.month)
            if key < last and key not in own_months:
                print(
                    f"[b2c3d4e5f6a8] user {user_id}: deleting payout {payout_id} dated "
                    f"{on_date}, in a month the balance chain skipped"
                )
                _run("DELETE FROM payouts WHERE id = :id", id=payout_id)

    # Ordered the same way as the app's balance chain.
    payouts_sql = (
        "SELECT p.id, p.date FROM payouts p "
        "JOIN payout_templates t ON t.id = p.payout_template_id "
        "WHERE p.user_id IS NOT DISTINCT FROM :user_id "
        "ORDER BY p.date, t.payout_day, p.id"
    )
    board_months = {(d.year, d.month) for _, d in _rows(payouts_sql, user_id=user_id)}
    needed = {key for rows in month_rows.values() for _, key in rows}
    if expense_count:
        # Recurring expenses were deducted in every CashFlowMonth, empty or not.
        needed |= own_months
    for year, month in sorted(needed - board_months):
        # From the current month on, every template gets its real board (what
        # visiting the month would have created); a zero-income one in its
        # place would stop that income ever being added. A past month only
        # gets a zero-income board to hold its rows and bills.
        upcoming = (year, month) >= (today.year, today.month)
        for template_id, day, channel_id, income in templates if upcoming else templates[:1]:
            on_date = date(year, month, min(day, calendar.monthrange(year, month)[1]))
            _insert(
                "INSERT INTO payouts "
                "(user_id, payout_template_id, date, income_amount, receiving_channel_id) "
                "VALUES (:user_id, :template_id, :date, :income, :channel_id)",
                user_id=user_id,
                template_id=template_id,
                date=on_date,
                income=income if upcoming else 0,
                channel_id=channel_id,
            )

    payouts = _rows(payouts_sql, user_id=user_id)
    earliest: dict[tuple[int, int], int] = {}
    for payout_id, on_date in payouts:
        earliest.setdefault((on_date.year, on_date.month), payout_id)

    _run(
        f"UPDATE expenses SET payout_template_id = :template_id WHERE {owned}",
        template_id=first_template_id,
        user_id=user_id,
    )
    one_time_month = dict(month_rows["one_time_expenses"])
    for row_id, spent_on in _rows(
        f"SELECT id, date FROM one_time_expenses WHERE {owned}", user_id=user_id
    ):
        before = [payout_id for payout_id, on_date in payouts if on_date <= spent_on]
        _run(
            "UPDATE one_time_expenses SET payout_id = :payout_id WHERE id = :id",
            payout_id=before[-1] if before else earliest[one_time_month[row_id]],
            id=row_id,
        )
    for table in _MONTH_TABLES[1:]:
        for row_id, key in month_rows[table]:
            _run(
                f"UPDATE {table} SET payout_id = :payout_id WHERE id = :id",
                payout_id=earliest[key],
                id=row_id,
            )
    return has_rows


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("needs_payout_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("expenses", sa.Column("payout_template_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "expenses_payout_template_id_fkey",
        "expenses",
        "payout_templates",
        ["payout_template_id"],
        ["id"],
    )
    for table in _MONTH_TABLES:
        op.add_column(table, sa.Column("payout_id", sa.Integer(), nullable=True))

    user_ids: list[int | None] = [row[0] for row in _rows("SELECT id FROM users")]
    for user_id in [*user_ids, None]:
        if _migrate_user(user_id, date.today()) and user_id is not None:
            _run("UPDATE users SET needs_payout_review = true WHERE id = :id", id=user_id)

    for table in _MONTH_TABLES:
        other = _UNIQUE_WITH.get(table)
        if other is not None:
            op.drop_constraint(f"{table}_cash_flow_month_id_{other}_key", table, type_="unique")
        op.drop_constraint(f"{table}_cash_flow_month_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "cash_flow_month_id")
        op.alter_column(table, "payout_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(f"{table}_payout_id_fkey", table, "payouts", ["payout_id"], ["id"])
        if other is not None:
            op.create_unique_constraint(f"{table}_payout_id_{other}_key", table, ["payout_id", other])
    op.drop_table("cash_flow_months")


def downgrade() -> None:
    op.create_table(
        "cash_flow_months",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "year", "month"),
    )

    month_ids: dict[tuple[int | None, int, int], int] = {}

    def month_id(user_id: int | None, on_date: date) -> int:
        key = (user_id, on_date.year, on_date.month)
        if key not in month_ids:
            month_ids[key] = _insert(
                "INSERT INTO cash_flow_months (user_id, year, month) "
                "VALUES (:user_id, :year, :month)",
                user_id=user_id,
                year=on_date.year,
                month=on_date.month,
            )
        return month_ids[key]

    for user_id, on_date in _rows("SELECT user_id, date FROM payouts"):
        month_id(user_id, on_date)

    for table in _MONTH_TABLES:
        op.add_column(table, sa.Column("cash_flow_month_id", sa.Integer(), nullable=True))
        # A one-time expense belongs to the month it was spent in; everything
        # else to its board's month.
        if table == "one_time_expenses":
            rows = _rows("SELECT id, user_id, date FROM one_time_expenses")
        else:
            rows = _rows(
                f"SELECT r.id, p.user_id, p.date FROM {table} r "
                "JOIN payouts p ON p.id = r.payout_id"
            )
        for row_id, user_id, on_date in rows:
            _run(
                f"UPDATE {table} SET cash_flow_month_id = :month_id WHERE id = :id",
                month_id=month_id(user_id, on_date),
                id=row_id,
            )

        other = _UNIQUE_WITH.get(table)
        if other is not None:
            op.drop_constraint(f"{table}_payout_id_{other}_key", table, type_="unique")
            # Several boards of one month can place the same node.
            _run(
                f"DELETE FROM {table} a USING {table} b "
                "WHERE a.cash_flow_month_id = b.cash_flow_month_id "
                f"AND a.{other} = b.{other} AND a.id > b.id"
            )
        op.drop_constraint(f"{table}_payout_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "payout_id")
        op.alter_column(table, "cash_flow_month_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(
            f"{table}_cash_flow_month_id_fkey",
            table,
            "cash_flow_months",
            ["cash_flow_month_id"],
            ["id"],
        )
        if other is not None:
            op.create_unique_constraint(
                f"{table}_cash_flow_month_id_{other}_key", table, ["cash_flow_month_id", other]
            )

    op.drop_constraint("expenses_payout_template_id_fkey", "expenses", type_="foreignkey")
    op.drop_column("expenses", "payout_template_id")
    op.drop_column("users", "needs_payout_review")
