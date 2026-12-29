""" "Today" follows the account's timezone. Every test pins the same instant,
late on 31 December in UTC, which is already 1 January 2027 in Manila."""

from collections.abc import Callable
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import clock, crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal

INSTANT = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
MANILA = ("Asia/Manila", date(2027, 1, 1))
NEW_YORK = ("America/New_York", date(2026, 12, 31))
BOTH = pytest.mark.parametrize("timezone,today", [MANILA, NEW_YORK], ids=["manila", "new_york"])

# Without the app shell, whose loading skeletons repeat page headings.
FRAGMENT = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _new_years_eve(freeze_instant: Callable[[datetime], None]) -> None:
    freeze_instant(INSTANT)


def _set_timezone(timezone: str | None) -> None:
    with TestingSessionLocal() as db:
        user = db.get(models.User, TEST_USER_ID)
        assert user is not None
        user.timezone = timezone
        db.commit()


def _setup(payout_day: int = 1) -> tuple[int, int]:
    """A channel and a payout on `payout_day`, with its first board."""
    with TestingSessionLocal() as db:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        template = crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(
                payout_day=payout_day, income_amount=1000, receiving_channel_id=channel.id
            ),
            TEST_USER_ID,
        )
        return channel.id, template.id


def _bill(channel_id: int, template_id: int, due_day: int = 31) -> int:
    with TestingSessionLocal() as db:
        data = schemas.ExpenseCreate(
            name="Rent",
            amount=100,
            channel_id=channel_id,
            payout_template_id=template_id,
            due_day=due_day,
        )
        return crud.create_expense(db, data, TEST_USER_ID).id


def _board_dates() -> list[date]:
    with TestingSessionLocal() as db:
        return list(db.scalars(select(models.Payout.date).order_by(models.Payout.date)))


@pytest.mark.parametrize(
    "timezone,expected",
    [
        MANILA,
        NEW_YORK,
        (None, date(2026, 12, 31)),
        ("", date(2026, 12, 31)),
        ("Mars/Olympus_Mons", date(2026, 12, 31)),
        ("../etc/passwd", date(2026, 12, 31)),
        ("America", date(2026, 12, 31)),
    ],
)
def test_today_in_a_timezone(timezone: str | None, expected: date) -> None:
    assert clock.today_in(timezone) == expected


@BOTH
def test_a_new_payouts_first_board(timezone: str, today: date) -> None:
    _set_timezone(timezone)
    _setup(payout_day=31)

    # The next 31st on or after the user's own today.
    assert _board_dates() == [date(today.year, today.month, 31)]


@BOTH
def test_paid_mark_is_written_and_read_in_the_same_month(
    client: TestClient, timezone: str, today: date
) -> None:
    _set_timezone(timezone)
    # A payout on the 31st has started by either today, so the bill shows this month.
    expense_id = _bill(*_setup(payout_day=31))

    page = client.patch(f"/expenses/{expense_id}/paid", data={"paid": "true"})

    assert 'data-f-payment="paid"' in page.text
    with TestingSessionLocal() as db:
        expense = db.get(models.Expense, expense_id)
        assert expense is not None
        assert (expense.paid_year, expense.paid_month) == (today.year, today.month)
        record = db.scalars(select(models.ExpensePayment)).one()
        assert (record.year, record.month) == (today.year, today.month)
    assert "cal-chip-paid" in client.get("/calendar", headers=FRAGMENT).text


@BOTH
def test_one_time_list_cutoff_and_empty_date(
    client: TestClient, timezone: str, today: date
) -> None:
    _set_timezone(timezone)
    channel_id, template_id = _setup()
    with TestingSessionLocal() as db:
        data = schemas.OneTimeExpenseCreate(
            name="Fireworks",
            amount=50,
            date=date(2026, 12, 30),
            channel_id=channel_id,
            payout_template_id=template_id,
        )
        crud.create_one_time_expense(db, data, TEST_USER_ID)

    page = client.get("/expenses", headers=FRAGMENT).text

    # The add form starts with no date (#334).
    assert f'value="{today.isoformat()}"' not in page
    assert ("Fireworks" in page) == (today.month == 12)


@BOTH
def test_cash_flow_and_calendar_open_on_the_local_month(
    client: TestClient, timezone: str, today: date
) -> None:
    _set_timezone(timezone)
    _setup()

    cashflow = client.get("/cashflow", headers=FRAGMENT).text
    calendar = client.get("/calendar", headers=FRAGMENT).text

    label = crud.month_label(today.year, today.month)
    assert label in cashflow and "Jump to today" not in cashflow
    assert label in calendar
    with TestingSessionLocal() as db:
        data = crud.calendar_page_data(db, TEST_USER_ID)
    assert data["selected"]["date"] == today
    assert data["selected"]["is_today"]


@BOTH
def test_overview_upcoming_uses_the_local_date(timezone: str, today: date) -> None:
    _set_timezone(timezone)
    channel_id, first = _setup()
    with TestingSessionLocal() as db:
        crud.update_payouts_per_month(db, crud.get_user(db, TEST_USER_ID), 2)  # type: ignore[arg-type]
        crud.create_payout_template(db, schemas.PayoutTemplateCreate(payout_day=31), TEST_USER_ID)

    with TestingSessionLocal() as db:
        data = crud.overview_page_data(db, TEST_USER_ID)

    # On the 31st that day's payout is next; on the 1st it's the 1st's.
    assert data["next_payout_label"] == crud.ordinal_label(today.day)


@pytest.mark.parametrize("timezone", [None, "Mars/Olympus_Mons", "../etc/passwd"])
def test_pages_survive_a_missing_or_bad_timezone(client: TestClient, timezone: str | None) -> None:
    _set_timezone(timezone)
    _bill(*_setup())

    for path in ("/overview", "/expenses", "/cashflow", "/calendar", "/account"):
        assert client.get(path).status_code == 200, path


def test_cash_flow_creates_no_board_before_the_first_one(
    client: TestClient, freeze_instant: Callable[[datetime], None]
) -> None:
    # Already January in UTC, so the first board is January's.
    freeze_instant(datetime(2027, 1, 1, 2, 0, tzinfo=UTC))
    channel_id, _ = _setup()
    # Still 31 December in New York.
    _set_timezone("America/New_York")

    for url in ("/cashflow", "/cashflow?year=2026&month=6"):
        page = client.get(url, headers=FRAGMENT)
        assert page.status_code == 200
        assert "before your first payout" in page.text

    assert _board_dates() == [date(2027, 1, 1)]
    with TestingSessionLocal() as db:
        board = db.scalars(select(models.Payout)).one()
        balances = {c.id: net for c, net in crud.channel_balances(db, board.id, TEST_USER_ID)}
    assert balances[channel_id] == 1000

    # Later months are still created on first view.
    client.get("/cashflow?year=2027&month=2", headers=FRAGMENT)
    assert _board_dates() == [date(2027, 1, 1), date(2027, 2, 1)]
