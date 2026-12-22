"""repoint OneTimeExpense/Transfer/GoalContribution/ChannelPlacement/GoalPlacement to Payout

Revision ID: 94dd5e044e4a
Revises: 5592463ccfd1
Create Date: 2026-12-22 00:00:00.000000

#240 phase 2/5: these 5 tables' `cycle_id` (-> cycles.id) becomes `payout_id`
(-> payouts.id). Payout rows don't exist yet (phase 1 only added the empty
table), so this migration backfills exactly one real Payout per existing
Cycle before repointing anything onto it -- there's a 1:1 Cycle<->Payout
relationship until a later phase of #240 introduces monthly generation, and
`app/crud.py`'s `create_cycle`/`delete_cycle` now keep that invariant going
forward for cycles created/deleted after this migration runs.

Hand-written (not autogenerate) since the date-backfill logic isn't
expressible as plain SQL -- `_most_recent_monthly_occurrence` below is
copied verbatim from `app/crud.py`'s function of the same name (migrations
shouldn't import `app.crud`, since that module's shape can change later and
break old migrations).

FK/unique constraint names below were read off the real schema via `psql`
(backslash-d <table>), not assumed -- four of the five tables still carry FK/unique
constraint names from when their column was named `payout_period_id`
(b076bbb01559_rename_payout_period_to_cycle.py renamed the column but not
the underlying constraint), so they don't all follow the same
`<table>_cycle_id_fkey`-style pattern `one_time_expenses` (added after that
rename) does.
"""
import calendar
from datetime import date as date_cls
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '94dd5e044e4a'
down_revision: Union[str, None] = '5592463ccfd1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _most_recent_monthly_occurrence(day: int, today: date_cls) -> date_cls:
    """The most recent calendar date <= today whose day-of-month is `day`,
    clamped to the last day of a shorter month (e.g. day=31 in April -> 30).
    Copied verbatim from app/crud.py's function of the same name."""
    year, month = today.year, today.month
    clamped = min(day, calendar.monthrange(year, month)[1])
    candidate = date_cls(year, month, clamped)
    if candidate <= today:
        return candidate
    month -= 1
    if month == 0:
        month, year = 12, year - 1
    clamped = min(day, calendar.monthrange(year, month)[1])
    return date_cls(year, month, clamped)


# (table, old FK constraint name, unique constraint info)
# unique constraint info is None for tables with no cycle_id-based unique,
# else (old unique constraint name, the other column in that unique pair).
_REPOINT_TABLES: tuple[tuple[str, str, tuple[str, str] | None], ...] = (
    ("one_time_expenses", "one_time_expenses_cycle_id_fkey", None),
    ("transfers", "transfers_payout_period_id_fkey", None),
    ("goal_contributions", "goal_contributions_payout_period_id_fkey", None),
    (
        "channel_placements",
        "channel_placements_payout_period_id_fkey",
        ("channel_placements_payout_period_id_channel_id_key", "channel_id"),
    ),
    (
        "goal_placements",
        "goal_placements_payout_period_id_fkey",
        ("goal_placements_payout_period_id_goal_id_key", "goal_id"),
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    today = date_cls.today()

    cycles = bind.execute(
        sa.text(
            "SELECT id, user_id, income_amount, receiving_channel_id, payout_day FROM cycles"
        )
    ).fetchall()

    # {cycle_id: new payout_id}, built as each Payout row is inserted.
    cycle_to_payout: dict[int, int] = {}
    for cycle_id, user_id, income_amount, receiving_channel_id, payout_day in cycles:
        occurrence = _most_recent_monthly_occurrence(payout_day, today)
        new_payout_id = bind.execute(
            sa.text(
                "INSERT INTO payouts (user_id, cycle_id, date, income_amount, "
                "receiving_channel_id) "
                "VALUES (:user_id, :cycle_id, :date, :income_amount, :receiving_channel_id) "
                "RETURNING id"
            ),
            {
                "user_id": user_id,
                "cycle_id": cycle_id,
                "date": occurrence,
                "income_amount": income_amount,
                "receiving_channel_id": receiving_channel_id,
            },
        ).scalar_one()
        cycle_to_payout[cycle_id] = new_payout_id

    for table, old_fk_name, unique_info in _REPOINT_TABLES:
        op.add_column(table, sa.Column("payout_id", sa.Integer(), nullable=True))
        for cycle_id, payout_id in cycle_to_payout.items():
            bind.execute(
                sa.text(f"UPDATE {table} SET payout_id = :payout_id WHERE cycle_id = :cycle_id"),
                {"payout_id": payout_id, "cycle_id": cycle_id},
            )
        op.alter_column(table, "payout_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(None, table, "payouts", ["payout_id"], ["id"])

        if unique_info is not None:
            old_unique_name, _other_col = unique_info
            op.drop_constraint(old_unique_name, table, type_="unique")
        op.drop_constraint(old_fk_name, table, type_="foreignkey")
        op.drop_column(table, "cycle_id")
        if unique_info is not None:
            _, other_col = unique_info
            op.create_unique_constraint(None, table, ["payout_id", other_col])


def downgrade() -> None:
    bind = op.get_bind()

    for table, old_fk_name, unique_info in _REPOINT_TABLES:
        if unique_info is not None:
            _, other_col = unique_info
            op.drop_constraint(f"{table}_payout_id_{other_col}_key", table, type_="unique")
        op.drop_constraint(f"{table}_payout_id_fkey", table, type_="foreignkey")

        op.add_column(table, sa.Column("cycle_id", sa.Integer(), nullable=True))
        bind.execute(
            sa.text(
                f"UPDATE {table} SET cycle_id = payouts.cycle_id "
                f"FROM payouts WHERE {table}.payout_id = payouts.id"
            )
        )
        op.alter_column(table, "cycle_id", existing_type=sa.Integer(), nullable=False)
        # Explicitly named to match the exact pre-upgrade constraint name
        # (rather than Postgres's auto-generated `{table}_cycle_id_fkey`) --
        # upgrade() looks constraints up by that exact name, so an
        # upgrade -> downgrade -> upgrade cycle must restore it precisely,
        # not just a same-shaped constraint under a different name.
        op.create_foreign_key(old_fk_name, table, "cycles", ["cycle_id"], ["id"])
        if unique_info is not None:
            old_unique_name, _ = unique_info
            op.create_unique_constraint(old_unique_name, table, ["cycle_id", other_col])

        op.drop_column(table, "payout_id")

    # Safe to wipe unconditionally -- this migration is the only thing that
    # has ever inserted into payouts (phase 1 only created the empty table).
    bind.execute(sa.text("DELETE FROM payouts"))
