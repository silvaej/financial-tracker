"""add channel qr code

Revision ID: a1b2c3d4e5f6
Revises: f990dafc1754
Create Date: 2026-12-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, None] = 'f990dafc1754'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('channels', sa.Column('qr_data', sa.LargeBinary(), nullable=True))
    op.add_column('channels', sa.Column('qr_mimetype', sa.String(length=50), nullable=True))


def downgrade() -> None:
    op.drop_column('channels', 'qr_mimetype')
    op.drop_column('channels', 'qr_data')
