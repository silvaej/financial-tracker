"""merge heads

Revision ID: d2e71c02da5e
Revises: 238a39a05214, 2c8938a20410
Create Date: 2026-12-22 20:56:22.800396

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd2e71c02da5e'
down_revision: Union[str, None] = ('238a39a05214', '2c8938a20410')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
