"""Runs the expense_payments migration and its backfill on SQLite."""

import importlib.util
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app import models

_PATH = Path("alembic/versions/c3d4e5f6a7b9_add_expense_payments.py")


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("payments_migration", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    """The schema as it was before the revision, with three bills in it."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    models.Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE expense_payments"))
        conn.execute(
            text(
                "INSERT INTO expenses "
                "(id, user_id, name, amount, channel_id, paid_year, paid_month, active) VALUES "
                "(1, 7, 'Paid', 1, 1, 2026, 11, 1), "
                "(2, 7, 'Never', 1, 1, NULL, NULL, 1), "
                "(3, NULL, 'Orphan', 1, 1, 2026, 12, 0)"
            )
        )
    yield engine
    engine.dispose()


def test_upgrade_backfills_each_mark_and_downgrade_keeps_the_columns(engine: Engine) -> None:
    migration = _load_migration()
    marks = text("SELECT id, paid_year, paid_month FROM expenses ORDER BY id")
    with engine.connect() as conn:
        before = conn.execute(marks).all()

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT user_id, expense_id, year, month FROM expense_payments ORDER BY expense_id"
            )
        ).all()
        assert rows == [(7, 1, 2026, 11), (None, 3, 2026, 12)]
        assert conn.execute(marks).all() == before

    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
    assert not inspect(engine).has_table("expense_payments")
    with engine.connect() as conn:
        assert conn.execute(marks).all() == before
