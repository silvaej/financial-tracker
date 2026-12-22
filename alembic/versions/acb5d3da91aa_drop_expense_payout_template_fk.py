"""drop expense payout template fk

Revision ID: acb5d3da91aa
Revises: 8903b96ccc70
Create Date: 2026-12-22 16:46:08.942832

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'acb5d3da91aa'
down_revision: Union[str, None] = '8903b96ccc70'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Expense no longer ties to one PayoutTemplate (#240 phase 4) -- Cash
    # Flow is becoming one combined canvas per calendar month, so a
    # recurring expense applies to every month regardless of which payout
    # template it was nominally tied to.
    op.drop_constraint('expenses_payout_period_id_fkey', 'expenses', type_='foreignkey')
    op.drop_column('expenses', 'payout_template_id')


def downgrade() -> None:
    # Schema is reversible, the data is not -- same precedent as
    # bafc51ed3cb6's funding_source_channel_id downgrade. There's no way to
    # know which template an expense used to belong to, so the column comes
    # back nullable and empty rather than guessed/backfilled.
    op.add_column('expenses', sa.Column('payout_template_id', sa.INTEGER(), autoincrement=False, nullable=True))
    op.create_foreign_key('expenses_payout_period_id_fkey', 'expenses', 'payout_templates', ['payout_template_id'], ['id'])
