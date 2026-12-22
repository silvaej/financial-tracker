"""rename cycle to payout template

Revision ID: 8903b96ccc70
Revises: 94dd5e044e4a
Create Date: 2026-12-23 00:13:02.841724

#240 phase 3/5: pure mechanical rename, no intended behavior change --
Cycle (the recurring payout definition) becomes PayoutTemplate, same style
as b076bbb01559_rename_payout_period_to_cycle.py's own precedent (hand-
written renames, not autogenerate, since autogenerate would emit a
destructive drop+create pair instead of detecting a rename). Constraint/
index names inherited from that earlier rename (e.g. still
"payout_periods_pkey", "expenses_payout_period_id_fkey") are deliberately
left as-is here too -- cosmetic only, not worth the extra risk, matching
that migration's own stated reasoning.

Three real changes beyond the table/column renames:
1. `payouts.cycle_id` -> `payouts.payout_template_id`. Not explicitly
   required by the phase-3 plan (which only calls out Expense's FK), but
   Payout is a lasting model (unlike ClosedCycle, deleted wholesale in
   phase 4) actively referencing this table, so leaving a stray
   `cycle_id` column on it would be exactly the kind of leftover
   confusing terminology this redesign exists to fix. A plain column
   rename -- the FK constraint keeps working against the renamed table
   automatically (Postgres tracks FKs by OID, not name).
2. `closed_cycles.cycle_id` keeps its column name (ClosedCycle's Python
   attribute stays `cycle_id` too -- see app/models.py) but its FK
   constraint is explicitly dropped and recreated against
   `payout_templates.id` for clarity, even though `op.rename_table` alone
   already keeps the existing constraint valid (same OID-tracking as
   above) -- this just gives the constraint a name that still makes sense
   post-rename instead of leaving it on an increasingly historical
   "payout_cycles_payout_period_id_fkey".
3. `users.cycles_per_month` is dropped outright -- fully superseded by
   `payouts_per_month` since phase 1's backfill (`UPDATE users SET
   payouts_per_month = cycles_per_month`). Guarded by a sanity check that
   aborts the migration if any row's two columns have since drifted
   apart (both are independently user-editable after phase 1), rather
   than silently discarding whichever one loses.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '8903b96ccc70'
down_revision: Union[str, None] = '94dd5e044e4a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # Sanity check before the irreversible drop below -- cycles_per_month
    # and payouts_per_month are independently user-editable (via /cycles/count
    # and, once #240 wires it up, a payouts_per_month equivalent) since
    # phase 1's one-time backfill, so they are not guaranteed to still
    # match. Dropping cycles_per_month silently would mean whichever value
    # the user actually relied on (if they'd drifted) quietly stops being
    # enforced. Abort rather than guess.
    mismatches = bind.execute(
        sa.text(
            "SELECT id, cycles_per_month, payouts_per_month FROM users "
            "WHERE cycles_per_month != payouts_per_month"
        )
    ).fetchall()
    if mismatches:
        raise RuntimeError(
            "Refusing to drop users.cycles_per_month: found "
            f"{len(mismatches)} user row(s) where it no longer matches "
            f"payouts_per_month: {list(mismatches)!r}. Resolve the drift "
            "(decide which value should win for each user) before "
            "re-running this migration."
        )

    # 1. Rename the recurring-definition table itself. Every existing FK
    #    that references cycles(id) (expenses, closed_cycles, payouts)
    #    keeps working automatically -- Postgres tracks foreign keys by the
    #    referenced table's OID, not its name.
    op.rename_table('cycles', 'payout_templates')

    # 2. Expense.cycle_id -> Expense.payout_template_id (the one column
    #    rename the phase-3 plan explicitly calls for). Expense is the only
    #    one of the five originally-repointed-in-phase-2 tables that still
    #    carries a direct cycle_id (the other four were repointed to
    #    payout_id in phase 2).
    op.alter_column('expenses', 'cycle_id', new_column_name='payout_template_id')

    # 3. Payout.cycle_id -> Payout.payout_template_id -- see module
    #    docstring point 1 above.
    op.alter_column('payouts', 'cycle_id', new_column_name='payout_template_id')

    # 4. ClosedCycle.cycle_id's FK constraint, explicitly repointed (column
    #    name unchanged) -- see module docstring point 2 above.
    op.drop_constraint(
        'payout_cycles_payout_period_id_fkey', 'closed_cycles', type_='foreignkey'
    )
    op.create_foreign_key(
        'closed_cycles_cycle_id_fkey',
        'closed_cycles',
        'payout_templates',
        ['cycle_id'],
        ['id'],
    )

    # 5. users.cycles_per_month, fully superseded -- see module docstring
    #    point 3 above.
    op.drop_column('users', 'cycles_per_month')


def downgrade() -> None:
    # cycles_per_month and payouts_per_month were confirmed equal for every
    # row right before the drop above, so re-deriving the former from the
    # latter is safe and exact, not a guess.
    op.add_column(
        'users',
        sa.Column('cycles_per_month', sa.Integer(), nullable=False, server_default='1'),
    )
    op.execute('UPDATE users SET cycles_per_month = payouts_per_month')

    # Rename the table back first -- the FK recreated just below targets it
    # by its restored name "cycles", so this must happen before that.
    op.rename_table('payout_templates', 'cycles')

    op.alter_column('expenses', 'payout_template_id', new_column_name='cycle_id')
    op.alter_column('payouts', 'payout_template_id', new_column_name='cycle_id')

    op.drop_constraint('closed_cycles_cycle_id_fkey', 'closed_cycles', type_='foreignkey')
    op.create_foreign_key(
        'payout_cycles_payout_period_id_fkey',
        'closed_cycles',
        'cycles',
        ['cycle_id'],
        ['id'],
    )
