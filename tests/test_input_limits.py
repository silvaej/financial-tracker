"""Form and query input that would be a 500 on Postgres: text longer than its
column, integers past the column's range and dates outside what month
arithmetic can hold. SQLite enforces none of the lengths, so each test asserts
the app's own refusal."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import crud, models
from app.config import settings
from tests.conftest import TestingSessionLocal, payout_id


def _count(model: type[Any]) -> int:
    with TestingSessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model)) or 0


def _channel(client: TestClient) -> str:
    client.post("/channels", data={"name": "Bank"})
    with TestingSessionLocal() as db:
        return str(db.scalars(select(models.Channel.id)).one())


def _named_forms(channel: str) -> dict[str, tuple[type[Any], int, dict[str, str]]]:
    expense = {"amount": "1", "channel_id": channel, "payout_template_id": payout_id()}
    return {
        "/channels": (models.Channel, 100, {"color": "#000000"}),
        "/expense-categories": (models.ExpenseCategory, 100, {"color": "#000000"}),
        "/expenses": (models.Expense, 255, expense),
        "/one-time-expenses": (
            models.OneTimeExpense,
            255,
            expense | {"date": date.today().isoformat()},
        ),
        "/assets": (models.Asset, 255, {"amount": "1"}),
        "/credit": (models.CreditLine, 255, {"limit": "10", "used": "0"}),
        "/goals": (models.Goal, 255, {"target": "10", "months": "1", "allocated": "0"}),
    }


@pytest.mark.parametrize(
    "url",
    [
        "/channels",
        "/expense-categories",
        "/expenses",
        "/one-time-expenses",
        "/assets",
        "/credit",
        "/goals",
    ],
)
def test_a_name_longer_than_its_column_is_refused_on_add_and_edit(
    client: TestClient, url: str
) -> None:
    model, limit, form = _named_forms(_channel(client))[url]
    before = _count(model)
    too_long = "x" * (limit + 1)

    added = client.post(url, data=form | {"name": too_long})

    assert added.status_code == 422
    assert f"at most {limit} characters" in added.json()["detail"]
    assert _count(model) == before

    # Exactly the limit fits.
    assert client.post(url, data=form | {"name": "y" * limit}).status_code == 200
    with TestingSessionLocal() as db:
        row = db.scalars(select(model).where(model.name == "y" * limit)).one().id
    edited = client.patch(f"{url}/{row}", data=form | {"name": too_long})
    assert edited.status_code == 422
    with TestingSessionLocal() as db:
        saved = db.get(model, row)
        assert saved is not None
        assert saved.name == "y" * limit


SHORT_COLUMNS = [
    ("/channels", "color", "#1234567"),
    ("/channels", "channel_type", "t" * 31),
    ("/expense-categories", "color", "#1234567"),
]


@pytest.mark.parametrize("url,field,value", SHORT_COLUMNS)
def test_other_short_columns_are_checked(
    client: TestClient, url: str, field: str, value: str
) -> None:
    response = client.post(url, data={"name": "a", field: value})

    assert response.status_code == 422
    assert field in response.json()["detail"]


@pytest.mark.parametrize("url,field,value", SHORT_COLUMNS)
def test_other_short_columns_are_checked_on_edit(
    client: TestClient, url: str, field: str, value: str
) -> None:
    model: type[Any] = models.Channel if url == "/channels" else models.ExpenseCategory
    client.post(url, data={"name": "a", "color": "#000000"})
    with TestingSessionLocal() as db:
        row = db.scalars(select(model.id)).one()

    response = client.patch(f"{url}/{row}", data={"name": "b", "color": "#000000", field: value})

    assert response.status_code == 422
    assert field in response.json()["detail"]
    with TestingSessionLocal() as db:
        saved = db.get(model, row)
        assert saved is not None
        assert (saved.name, saved.color) == ("a", "#000000")


@pytest.mark.parametrize("count", ["32", "99999999999"])
def test_too_many_payouts_per_month_is_refused(client: TestClient, count: str) -> None:
    response = client.patch("/payout-templates/count", data={"payouts_per_month": count})

    assert response.status_code == 422
    assert "less than or equal to 31" in response.json()["detail"]
    with TestingSessionLocal() as db:
        assert db.scalars(select(models.User.payouts_per_month)).one() == 1


@pytest.mark.parametrize("on", ["0001-01-01", "1999-12-31", "2101-01-01", "9999-12-31"])
def test_a_one_time_expense_date_out_of_range_is_refused(client: TestClient, on: str) -> None:
    form = {
        "name": "a",
        "amount": "1",
        "channel_id": _channel(client),
        "payout_template_id": payout_id(),
    }

    added = client.post("/one-time-expenses", data=form | {"date": on})

    assert added.status_code == 422
    assert added.json()["detail"].startswith("date:")
    assert _count(models.OneTimeExpense) == 0

    client.post("/one-time-expenses", data=form | {"date": date.today().isoformat()})
    with TestingSessionLocal() as db:
        row = db.scalars(select(models.OneTimeExpense.id)).one()
    edited = client.patch(f"/one-time-expenses/{row}", data=form | {"date": on})
    assert edited.status_code == 422


@pytest.mark.parametrize(
    "query",
    [
        "year=2026&month=13",
        "year=2026&month=0",
        "year=0&month=1",
        "year=1&month=1",
        "year=9999&month=12",
        "year=99999999999&month=1",
    ],
)
@pytest.mark.parametrize("path", ["/calendar", "/cashflow"])
def test_an_invalid_month_shows_the_current_one(client: TestClient, path: str, query: str) -> None:
    payout_id()

    response = client.get(f"{path}?{query}")

    assert response.status_code == 200
    today = date.today()
    assert crud.month_label(today.year, today.month) in response.text
    with TestingSessionLocal() as db:
        assert all(abs(d.year - today.year) <= 1 for d in db.scalars(select(models.Payout.date)))


@pytest.mark.parametrize("on", ["0001-01-01", "9999-12-31"])
def test_a_calendar_day_out_of_range_shows_the_default_day(client: TestClient, on: str) -> None:
    payout_id()
    today = date.today()

    response = client.get(f"/calendar/day?year={today.year}&month={today.month}&date={on}")

    assert response.status_code == 200
    with TestingSessionLocal() as db:
        assert all(abs(d.year - today.year) <= 1 for d in db.scalars(select(models.Payout.date)))


def test_a_non_whole_due_day_is_refused(client: TestClient) -> None:
    response = client.post(
        "/expenses",
        data={
            "name": "a",
            "amount": "1",
            "channel_id": _channel(client),
            "payout_template_id": payout_id(),
            "due_day": "1e1",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Enter a whole number."


@pytest.mark.parametrize(
    "form",
    [
        {"max_uses": "99999999999", "expires_days": ""},
        {"max_uses": "1", "expires_days": "99999999999"},
        {"max_uses": "1", "expires_days": "soon"},
    ],
)
def test_signup_key_numbers_out_of_range_are_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, form: dict[str, str]
) -> None:
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")

    response = client.post("/admin/signup-keys", data=form)

    assert response.status_code == 422
    assert _count(models.SignupKey) == 0
