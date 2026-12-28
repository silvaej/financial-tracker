"""Duplicate names (#307) and the amount and number limits of #310."""

from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id, payout_id

NAMED = [("/channels", models.Channel), ("/expense-categories", models.ExpenseCategory)]


def _names(model: type[models.Channel] | type[models.ExpenseCategory]) -> list[str]:
    with TestingSessionLocal() as db:
        return sorted(db.scalars(select(model.name)))


@pytest.mark.parametrize("url,model", NAMED)
def test_adding_a_taken_name_is_refused(
    client: TestClient, url: str, model: type[models.Channel]
) -> None:
    form = {"name": "Food", "color": "#000000"}
    assert client.post(url, data=form).status_code == 200

    response = client.post(url, data=form | {"name": " Food "})

    assert response.status_code == 409
    assert 'named "Food"' in response.json()["detail"]
    assert _names(model) == ["Food"]


@pytest.mark.parametrize("url,model", NAMED)
def test_renaming_to_a_taken_name_saves_nothing(
    client: TestClient, url: str, model: type[models.Channel]
) -> None:
    for name in ("Food", "Rent"):
        client.post(url, data={"name": name, "color": "#000000"})
    with TestingSessionLocal() as db:
        rent = db.scalars(select(model).where(model.name == "Rent")).one().id

    response = client.patch(f"{url}/{rent}", data={"name": "Food", "color": "#111111"})

    assert response.status_code == 409
    with TestingSessionLocal() as db:
        row = db.get(model, rent)
        assert row is not None
        assert (row.name, row.color) == ("Rent", "#000000")
    # Its own name is not "taken".
    own = client.patch(f"{url}/{rent}", data={"name": "Rent", "color": "#111111"})
    assert own.status_code == 200


def _goal(months: int = 1, allocated: float = 0, starting: float = 0) -> int:
    """Written straight to the database, to stand in for rows stored before
    these limits."""
    with TestingSessionLocal() as db:
        goal = models.Goal(
            user_id=TEST_USER_ID,
            name="g",
            target=1000,
            months=months,
            allocated=allocated,
            starting_allocated=starting,
        )
        db.add(goal)
        db.commit()
        return goal.id


def _edit(client: TestClient, goal: int, **changes: str) -> tuple[int, str]:
    form = {"name": "g", "target": "1000", "months": "1", "allocated": "0"} | changes
    response = client.patch(f"/goals/{goal}", data=form)
    return response.status_code, "" if response.status_code == 200 else response.json()["detail"]


def _saved(goal: int) -> tuple[str, float, float, int]:
    with TestingSessionLocal() as db:
        row = db.get(models.Goal, goal)
        assert row is not None
        return row.name, float(row.allocated), float(row.starting_allocated), row.months


def test_saved_amount_cannot_be_edited_below_contributions(client: TestClient) -> None:
    # 300 contributed, 200 before that.
    goal = _goal(allocated=500, starting=200)

    status, detail = _edit(client, goal, allocated="299.99")

    assert status == 422
    assert detail.startswith("300.00 has already been added")
    assert _saved(goal) == ("g", 500, 200, 1)
    assert _edit(client, goal, allocated="300")[0] == 200
    assert _saved(goal) == ("g", 300, 0, 1)


def test_saved_amount_cannot_be_made_negative(client: TestClient) -> None:
    goal = _goal()

    assert _edit(client, goal, allocated="-1") == (422, "The saved amount can't be negative.")


@pytest.mark.parametrize("allocated", [500.0, -100.0])
def test_goal_with_a_negative_starting_amount_stays_editable(
    client: TestClient, allocated: float
) -> None:
    starting = allocated - 800
    goal = _goal(allocated=allocated, starting=starting)

    assert _edit(client, goal, name="New", allocated=str(allocated))[0] == 200
    assert _saved(goal) == ("New", allocated, starting, 1)
    # Toward zero is fine, further from it isn't.
    assert _edit(client, goal, allocated=str(allocated - 1))[0] == 422
    assert _edit(client, goal, allocated=str(allocated + 50))[0] == 200
    assert _saved(goal)[1:3] == (allocated + 50, starting + 50)


def test_floor_is_reported_instead_of_amount_too_large(client: TestClient) -> None:
    # Contributions past what one column holds, offset by a negative start.
    goal = _goal(allocated=90_000_000, starting=-60_000_000)

    status, detail = _edit(client, goal, allocated="0")

    assert status == 422
    assert detail == "The saved amount can't be less than 90,000,000.00."


def test_negative_contributions_cannot_overflow_the_starting_amount(
    client: TestClient,
) -> None:
    # -50 contributed, as the canvas could save before #310.
    goal = _goal(allocated=100, starting=150)

    assert _edit(client, goal, allocated="99999999.99") == (422, crud.AMOUNT_TOO_LARGE)
    assert _edit(client, goal, allocated="-10") == (422, "The saved amount can't be negative.")
    assert _saved(goal) == ("g", 100, 150, 1)


def test_progress_bar_of_a_negative_goal_is_empty(client: TestClient) -> None:
    _goal(allocated=-100, starting=-100)

    assert 'style="width: 0.0%"' in client.get("/goals").text


@pytest.mark.parametrize("months", ["1201", "99999999999999999999"])
def test_goal_months_have_an_upper_limit(client: TestClient, months: str) -> None:
    create = client.post("/goals", data={"name": "n", "target": "10", "months": months})
    goal = _goal()

    assert create.status_code == 422
    assert _edit(client, goal, months=months)[0] == 422
    assert _saved(goal) == ("g", 0, 0, 1)
    with TestingSessionLocal() as db:
        assert len(crud.list_goals(db, TEST_USER_ID)) == 1
    assert _edit(client, goal, months="1200")[0] == 200


def test_goal_already_over_the_month_limit_stays_editable(client: TestClient) -> None:
    goal = _goal(months=5000)

    assert 'max="5000"' in client.get("/goals").text
    assert _edit(client, goal, name="New", months="5000")[0] == 200
    assert _saved(goal) == ("New", 0, 0, 5000)


def _canvas(amount: float, kind: str) -> tuple[str, dict]:
    board = board_id(payout_id())
    with TestingSessionLocal() as db:
        a, b = (
            crud.create_channel(db, schemas.ChannelCreate(name=n), TEST_USER_ID).id
            for n in ("A", "B")
        )
    goal = _goal()
    if kind == "transfer":
        edge = {"from_channel_id": a, "to_channel_id": b, "amount": amount}
        return board, {"transfers": [edge]}
    edge = {"channel_id": a, "goal_id": goal, "amount": amount}
    return board, {"goal_contributions": [edge]}


@pytest.mark.parametrize("action", ["save", "preview"])
@pytest.mark.parametrize("kind", ["transfer", "goal"])
def test_canvas_refuses_negative_amounts(client: TestClient, action: str, kind: str) -> None:
    board, payload = _canvas(-0.01, kind)

    response = client.post(f"/cashflow/{board}/{action}", json=payload)

    assert response.status_code == 422
    assert "can't be negative" in response.json()["detail"]
    with TestingSessionLocal() as db:
        assert not list(db.scalars(select(models.Transfer)))
        assert not list(db.scalars(select(models.GoalContribution)))


@pytest.mark.parametrize("action", ["save", "preview"])
def test_canvas_accepts_a_connection_with_no_amount_yet(client: TestClient, action: str) -> None:
    board, payload = _canvas(0, "transfer")

    assert client.post(f"/cashflow/{board}/{action}", json=payload).status_code == 200


@pytest.mark.parametrize("day,first", [(1, date(2027, 1, 1)), (15, date(2026, 12, 15))])
def test_first_board_is_dated_by_the_same_clock_as_the_pages(
    client: TestClient, freeze_today: Callable[[date], None], day: int, first: date
) -> None:
    freeze_today(date(2027, 1, 1))

    client.post("/payout-templates", data={"payout_day": str(day)})

    with TestingSessionLocal() as db:
        assert list(db.scalars(select(models.Payout.date))) == [first]
