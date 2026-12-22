"""introduce CashFlowMonth, repoint 5 models onto it, drop ClosedCycle

Revision ID: dfdbbcc171e7
Revises: acb5d3da91aa
Create Date: 2026-12-23 00:00:00.000000

#240 phase 5a: Cash Flow collapses from "one canvas per recurring
PayoutTemplate" to "one combined canvas per calendar month". OneTimeExpense/
Transfer/GoalContribution/ChannelPlacement/GoalPlacement move off `payout_id`
(-> payouts.id) onto a new `cash_flow_month_id` (-> cash_flow_months.id) --
a new CashFlowMonth row per distinct (user_id, year, month), shared by every
PayoutTemplate whose Payout lands in it.

Hand-written (not autogenerate), same spirit as
94dd5e044e4a_repoint_cycle_fks_to_payout.py (read that one first for the
established technique: `bind = op.get_bind()`, raw SQL via `sa.text(...)`,
building an in-Python id-mapping dict, backfilling in a loop) but with a
real *merge* step this time: multiple existing Payouts (one per
PayoutTemplate) can land in the same (year, month) and must collapse onto
the same CashFlowMonth row, which can in turn produce duplicate
(cash_flow_month_id, channel_id)/(cash_flow_month_id, goal_id) pairs on
channel_placements/goal_placements that didn't exist before (two different
PayoutTemplates each independently placed the same channel/goal on their
own, now-merged, canvases) -- see the collision handling below.

OneTimeExpense is the one exception to "derive the month from the owning
Payout": it already carries its own real `date` column, independent of
whichever PayoutTemplate its (now vestigial, ownership-only) `cycle_id`
pointed at, so its target CashFlowMonth is derived from that `date` directly
-- not from its old `payout_id`.

This migration also drops the ClosedCycle subsystem (`closed_cycles`,
`closed_cycle_balances`) entirely -- see CLAUDE.md/task notes for #240 phase
5a: there's nothing left to snapshot once Cash Flow balances are always
computed live from real CashFlowMonth history instead of a per-template
recurring chain.

FK/unique constraint names below were read off the real schema via `psql`
(backslash-d <table>) against a real Postgres instance, not assumed.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "dfdbbcc171e7"
down_revision: Union[str, None] = "acb5d3da91aa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (table, old FK constraint name on payout_id, unique constraint info).
# Unique constraint info is None for tables with no payout_id-based unique,
# else (old unique constraint name, the other column in that unique pair).
_REPOINT_VIA_PAYOUT: tuple[tuple[str, str, tuple[str, str] | None], ...] = (
    ("transfers", "transfers_payout_id_fkey", None),
    ("goal_contributions", "goal_contributions_payout_id_fkey", None),
    (
        "channel_placements",
        "channel_placements_payout_id_fkey",
        ("channel_placements_payout_id_channel_id_key", "channel_id"),
    ),
    (
        "goal_placements",
        "goal_placements_payout_id_fkey",
        ("goal_placements_payout_id_goal_id_key", "goal_id"),
    ),
)


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Create cash_flow_months.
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

    # 2. Every distinct (user_id, year, month) that needs a CashFlowMonth
    #    row, from TWO sources: (a) every existing Payout's own `date`
    #    (feeds transfers/goal_contributions/channel_placements/
    #    goal_placements, via the Payout each currently points at), and
    #    (b) every existing OneTimeExpense's own `date` (feeds
    #    OneTimeExpense directly, independent of its current payout_id).
    #    Pulled into Python and read via `.year`/`.month` on the real
    #    `date` objects psycopg2 returns -- simpler than EXTRACT() here
    #    since every row needs visiting anyway to build the id maps below.
    payout_rows = bind.execute(sa.text("SELECT id, user_id, date FROM payouts")).fetchall()
    one_time_expense_rows = bind.execute(
        sa.text("SELECT id, user_id, date FROM one_time_expenses")
    ).fetchall()

    distinct_triples: set[tuple[int | None, int, int]] = set()
    for _id, user_id, occurrence in payout_rows:
        distinct_triples.add((user_id, occurrence.year, occurrence.month))
    for _id, user_id, occurrence in one_time_expense_rows:
        distinct_triples.add((user_id, occurrence.year, occurrence.month))

    # {(user_id, year, month): cash_flow_month_id}
    month_map: dict[tuple[int | None, int, int], int] = {}
    for user_id, year, month in distinct_triples:
        new_id = bind.execute(
            sa.text(
                "INSERT INTO cash_flow_months (user_id, year, month) "
                "VALUES (:user_id, :year, :month) RETURNING id"
            ),
            {"user_id": user_id, "year": year, "month": month},
        ).scalar_one()
        month_map[(user_id, year, month)] = new_id

    # payout_id -> cash_flow_month_id, for the 4 Payout-anchored tables.
    payout_to_month: dict[int, int] = {
        payout_id: month_map[(user_id, occurrence.year, occurrence.month)]
        for payout_id, user_id, occurrence in payout_rows
    }

    # 3. Repoint the 4 Payout-anchored tables onto cash_flow_months.
    for table, old_fk_name, unique_info in _REPOINT_VIA_PAYOUT:
        op.add_column(table, sa.Column("cash_flow_month_id", sa.Integer(), nullable=True))
        rows = bind.execute(sa.text(f"SELECT id, payout_id FROM {table}")).fetchall()
        for row_id, payout_id in rows:
            bind.execute(
                sa.text(f"UPDATE {table} SET cash_flow_month_id = :cfm_id WHERE id = :row_id"),
                {"cfm_id": payout_to_month[payout_id], "row_id": row_id},
            )
        op.alter_column(table, "cash_flow_month_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(None, table, "cash_flow_months", ["cash_flow_month_id"], ["id"])

        if unique_info is not None:
            old_unique_name, other_col = unique_info
            # 4. Collision handling: the merge above can produce duplicate
            #    (cash_flow_month_id, other_col) pairs -- two different
            #    PayoutTemplates' Payouts landed in the same month AND the
            #    same channel/goal was independently placed on both
            #    templates' old canvases. Resolve before adding the new
            #    unique constraint: keep the lowest id, delete the rest,
            #    printing a notice for each duplicate group resolved.
            dupes = bind.execute(
                sa.text(
                    f"SELECT cash_flow_month_id, {other_col}, array_agg(id ORDER BY id) "
                    f"FROM {table} GROUP BY cash_flow_month_id, {other_col} "
                    "HAVING count(*) > 1"
                )
            ).fetchall()
            for cfm_id, other_val, ids in dupes:
                keep_id, *drop_ids = ids
                print(
                    f"[dfdbbcc171e7] {table}: duplicate (cash_flow_month_id={cfm_id}, "
                    f"{other_col}={other_val}) after merging onto one combined month -- "
                    f"keeping id={keep_id}, deleting id(s)={drop_ids}"
                )
                for drop_id in drop_ids:
                    bind.execute(
                        sa.text(f"DELETE FROM {table} WHERE id = :drop_id"),
                        {"drop_id": drop_id},
                    )
            op.drop_constraint(old_unique_name, table, type_="unique")

        op.drop_constraint(old_fk_name, table, type_="foreignkey")
        op.drop_column(table, "payout_id")

        if unique_info is not None:
            _, other_col = unique_info
            op.create_unique_constraint(None, table, ["cash_flow_month_id", other_col])

    # 5. one_time_expenses: resolve cash_flow_month_id from its own `date`
    #    directly, not from its old payout_id (see module docstring).
    op.add_column(
        "one_time_expenses", sa.Column("cash_flow_month_id", sa.Integer(), nullable=True)
    )
    for ote_id, user_id, occurrence in one_time_expense_rows:
        cfm_id = month_map[(user_id, occurrence.year, occurrence.month)]
        bind.execute(
            sa.text("UPDATE one_time_expenses SET cash_flow_month_id = :cfm_id WHERE id = :id"),
            {"cfm_id": cfm_id, "id": ote_id},
        )
    op.alter_column(
        "one_time_expenses", "cash_flow_month_id", existing_type=sa.Integer(), nullable=False
    )
    op.create_foreign_key(
        None, "one_time_expenses", "cash_flow_months", ["cash_flow_month_id"], ["id"]
    )
    op.drop_constraint("one_time_expenses_payout_id_fkey", "one_time_expenses", type_="foreignkey")
    op.drop_column("one_time_expenses", "payout_id")

    # 6. Drop the ClosedCycle subsystem entirely -- there's nothing left to
    #    snapshot once balances are always computed live from real
    #    CashFlowMonth history. Balances table (the child) first.
    op.drop_table("closed_cycle_balances")
    op.drop_table("closed_cycles")


def downgrade() -> None:
    bind = op.get_bind()

    # 1. Recreate closed_cycles/closed_cycle_balances in their pre-migration
    #    shape (same names Postgres originally assigned, back from when
    #    this table was called "payout_cycles" -- read off the real schema
    #    via psql). Empty -- their historical snapshot data is not
    #    recoverable, same "schema reversible, data mapping is not exact"
    #    precedent as acb5d3da91aa's Expense.payout_template_id downgrade.
    op.create_table(
        "closed_cycles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("cycle_id", sa.Integer(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("income_amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("receiving_channel_name", sa.String(100), nullable=True),
        sa.Column("payout_day", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(
            ["cycle_id"], ["payout_templates.id"], name="closed_cycles_cycle_id_fkey"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="payout_cycles_user_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="payout_cycles_pkey"),
    )
    op.create_table(
        "closed_cycle_balances",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("closed_cycle_id", sa.Integer(), nullable=False),
        sa.Column("channel_name", sa.String(100), nullable=False),
        sa.Column("channel_color", sa.String(7), nullable=False),
        sa.Column("income", sa.Numeric(10, 2), nullable=False),
        sa.Column("transfers_net", sa.Numeric(10, 2), nullable=False),
        sa.Column("expenses_total", sa.Numeric(10, 2), nullable=False),
        sa.Column("net", sa.Numeric(10, 2), nullable=False),
        sa.ForeignKeyConstraint(
            ["closed_cycle_id"],
            ["closed_cycles.id"],
            name="payout_cycle_balances_payout_cycle_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="payout_cycle_balances_pkey"),
    )

    # 2. Build a {cash_flow_month_id: payout_id} map for backfilling
    #    payout_id back onto the 5 models -- picking any Payout belonging to
    #    the same user that falls in that CashFlowMonth's (year, month).
    #    This is lossy if multiple PayoutTemplates shared the month (the
    #    common #240-phase-5a case): there's no record any more of which
    #    specific template's payout a given row used to point at, so this
    #    just picks one deterministically (lowest id) rather than guessing.
    #    Every row in the 5 tables implies at least one owned PayoutTemplate
    #    (and therefore Payout) exists for that user -- creating any of them
    #    requires one -- so a user-only fallback (ignoring month) covers the
    #    rare case of a CashFlowMonth with no Payout of its own (e.g. one
    #    created purely from a OneTimeExpense logged for a month with no
    #    payout template's payday in it).
    cash_flow_months = bind.execute(
        sa.text("SELECT id, user_id, year, month FROM cash_flow_months")
    ).fetchall()
    payout_for_month: dict[int, int] = {}
    for cfm_id, user_id, year, month in cash_flow_months:
        payout_id = bind.execute(
            sa.text(
                "SELECT id FROM payouts WHERE user_id IS NOT DISTINCT FROM :user_id "
                "AND EXTRACT(YEAR FROM date)::int = :year "
                "AND EXTRACT(MONTH FROM date)::int = :month "
                "ORDER BY id LIMIT 1"
            ),
            {"user_id": user_id, "year": year, "month": month},
        ).scalar()
        if payout_id is None:
            payout_id = bind.execute(
                sa.text(
                    "SELECT id FROM payouts WHERE user_id IS NOT DISTINCT FROM :user_id "
                    "ORDER BY id LIMIT 1"
                ),
                {"user_id": user_id},
            ).scalar()
        if payout_id is not None:
            payout_for_month[cfm_id] = payout_id

    # 3. one_time_expenses: restore payout_id first (reverse of step 5
    #    above).
    op.add_column("one_time_expenses", sa.Column("payout_id", sa.Integer(), nullable=True))
    rows = bind.execute(sa.text("SELECT id, cash_flow_month_id FROM one_time_expenses")).fetchall()
    for row_id, cfm_id in rows:
        bind.execute(
            sa.text("UPDATE one_time_expenses SET payout_id = :payout_id WHERE id = :row_id"),
            {"payout_id": payout_for_month.get(cfm_id), "row_id": row_id},
        )
    op.alter_column("one_time_expenses", "payout_id", existing_type=sa.Integer(), nullable=False)
    op.create_foreign_key(
        "one_time_expenses_payout_id_fkey", "one_time_expenses", "payouts", ["payout_id"], ["id"]
    )
    op.drop_constraint(
        "one_time_expenses_cash_flow_month_id_fkey", "one_time_expenses", type_="foreignkey"
    )
    op.drop_column("one_time_expenses", "cash_flow_month_id")

    # 4. Repoint the 4 CashFlowMonth-anchored tables back onto Payout.
    for table, old_fk_name, unique_info in reversed(_REPOINT_VIA_PAYOUT):
        if unique_info is not None:
            _, other_col = unique_info
            op.drop_constraint(
                f"{table}_cash_flow_month_id_{other_col}_key", table, type_="unique"
            )
        op.drop_constraint(f"{table}_cash_flow_month_id_fkey", table, type_="foreignkey")

        op.add_column(table, sa.Column("payout_id", sa.Integer(), nullable=True))
        rows = bind.execute(sa.text(f"SELECT id, cash_flow_month_id FROM {table}")).fetchall()
        for row_id, cfm_id in rows:
            bind.execute(
                sa.text(f"UPDATE {table} SET payout_id = :payout_id WHERE id = :row_id"),
                {"payout_id": payout_for_month.get(cfm_id), "row_id": row_id},
            )
        op.alter_column(table, "payout_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(old_fk_name, table, "payouts", ["payout_id"], ["id"])
        if unique_info is not None:
            old_unique_name, other_col = unique_info
            op.create_unique_constraint(old_unique_name, table, ["payout_id", other_col])

        op.drop_column(table, "cash_flow_month_id")

    # 5. Drop cash_flow_months last -- nothing references it any more.
    op.drop_table("cash_flow_months")
