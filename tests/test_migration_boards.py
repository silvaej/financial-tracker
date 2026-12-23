"""Runs the data step of the one-board-per-payout migration (#271) on SQLite:
the current schema plus the old cash_flow_months columns, then real balances."""

import importlib.util
import sqlite3
from collections.abc import Generator
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import crud, models

# Python 3.12's default sqlite3 date adapters, needed for the raw SQL reads.
pytestmark = pytest.mark.filterwarnings("ignore:The default date:DeprecationWarning")

TODAY = date(2026, 12, 24)
_PATH = Path("alembic/versions/b2c3d4e5f6a8_one_board_per_payout.py")


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("boards_migration", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    # The migration reads dates with raw SQL, so SQLite has to return date objects.
    engine = create_engine(
        "sqlite://",
        connect_args={"detect_types": sqlite3.PARSE_DECLTYPES},
        native_datetime=True,
        poolclass=StaticPool,
    )
    models.Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE cash_flow_months "
                "(id INTEGER PRIMARY KEY, user_id INTEGER, year INTEGER, month INTEGER)"
            )
        )
        for table in (
            "one_time_expenses",
            "transfers",
            "goal_contributions",
            "channel_placements",
            "goal_placements",
        ):
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN cash_flow_month_id INTEGER"))
    yield engine
    engine.dispose()


def _old_data(db: Session, months: list[tuple[int, int]]) -> tuple[int, int, dict[Any, int]]:
    """A user with a 15th (50,000) and a 30th (30,000) payout, their Nov 30 and
    Dec 15 payouts, a 20,000 bill and the given CashFlowMonths."""
    user = models.User(email="a@example.com")
    db.add(user)
    db.flush()
    channel = models.Channel(user_id=user.id, name="BPI", color="#000000")
    db.add(channel)
    db.flush()
    for day, income, on_date in ((15, 50000, date(2026, 12, 15)), (30, 30000, date(2026, 11, 30))):
        template = models.PayoutTemplate(
            user_id=user.id, payout_day=day, income_amount=income, receiving_channel_id=channel.id
        )
        db.add(template)
        db.flush()
        db.add(
            models.Payout(
                user_id=user.id,
                payout_template_id=template.id,
                date=on_date,
                income_amount=income,
                receiving_channel_id=channel.id,
            )
        )
    db.add(models.Expense(user_id=user.id, name="Bill", amount=20000, channel_id=channel.id))
    month_ids = {}
    for month_id, (year, month) in enumerate(months, start=1):
        db.execute(
            text("INSERT INTO cash_flow_months VALUES (:id, :user_id, :year, :month)"),
            {"id": month_id, "user_id": user.id, "year": year, "month": month},
        )
        month_ids[(year, month)] = month_id
    db.commit()
    return user.id, channel.id, month_ids


def _add_one_time(db: Session, user_id: int, channel_id: int, on: date, month_id: int) -> int:
    expense = models.OneTimeExpense(
        user_id=user_id, name="One", amount=100, channel_id=channel_id, date=on, payout_id=0
    )
    db.add(expense)
    db.flush()
    db.execute(
        text("UPDATE one_time_expenses SET cash_flow_month_id = :month WHERE id = :id"),
        {"month": month_id, "id": expense.id},
    )
    db.commit()
    return expense.id


def _migrate(engine: Engine, user_id: int) -> None:
    migration = _load_migration()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        assert migration._migrate_user(user_id, TODAY)


def _month_ends(db: Session, user_id: int) -> dict[tuple[int, int], float]:
    ledger = crud._board_ledger(db, user_id)
    return {(p.date.year, p.date.month): ledger.balances[p.id][0][1] for p in ledger.payouts}


def test_an_upcoming_month_without_payouts_gets_every_templates_income(engine: Engine) -> None:
    with Session(engine) as db:
        user_id, channel_id, months = _old_data(db, [(2026, 11), (2026, 12), (2027, 1)])
        expense_id = _add_one_time(db, user_id, channel_id, date(2027, 1, 20), months[(2027, 1)])

    _migrate(engine, user_id)

    with Session(engine) as db:
        # Nov 30k - 20k; Dec +50k - 20k; Jan +80k - 20k - 100.
        assert _month_ends(db, user_id) == {
            (2026, 11): 10000,
            (2026, 12): 40000,
            (2027, 1): 99900,
        }
        expense = db.get(models.OneTimeExpense, expense_id)
        assert expense is not None and expense.payout.date == date(2027, 1, 15)


def test_an_upcoming_month_emptied_of_rows_gets_every_templates_income(engine: Engine) -> None:
    with Session(engine) as db:
        user_id, _, _ = _old_data(db, [(2026, 11), (2026, 12), (2027, 1)])

    _migrate(engine, user_id)

    with Session(engine) as db:
        assert _month_ends(db, user_id)[(2027, 1)] == 100000


def test_a_past_month_without_payouts_gets_one_zero_income_board(engine: Engine) -> None:
    with Session(engine) as db:
        user_id, channel_id, months = _old_data(db, [(2026, 10), (2026, 11), (2026, 12)])
        _add_one_time(db, user_id, channel_id, date(2026, 10, 5), months[(2026, 10)])

    _migrate(engine, user_id)

    with Session(engine) as db:
        october = [p for p in db.scalars(select(models.Payout)) if p.date.month == 10]
        assert [(p.date.day, p.income_amount) for p in october] == [(15, 0)]
        # Oct -20k - 100; Nov +30k - 20k; Dec +50k - 20k.
        assert list(_month_ends(db, user_id).values()) == [-20100, -10100, 19900]
        user = db.get(models.User, user_id)
        assert user is not None
        assert all(e.payout_template_id for e in db.scalars(select(models.Expense)))
