"""Money columns are Numeric(10, 2). Postgres answers a larger value with a 500
but SQLite stores it, so these check the rejection itself."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id, payout_id

TOO_MUCH = "999999999999"
MOST = 99_999_999.99

MONEY_COLUMNS: tuple[Any, ...] = (
    models.Channel.current_amount,
    models.PayoutTemplate.income_amount,
    models.Payout.income_amount,
    models.Expense.amount,
    models.OneTimeExpense.amount,
    models.Transfer.amount,
    models.Goal.target,
    models.Goal.allocated,
    models.Goal.starting_allocated,
    models.GoalContribution.amount,
    models.CreditLine.limit,
    models.CreditLine.used,
    models.Asset.amount,
)


def _stored() -> list[list[float]]:
    db = TestingSessionLocal()
    try:
        return [sorted(float(v) for v in db.scalars(select(c))) for c in MONEY_COLUMNS]
    finally:
        db.close()


@pytest.fixture
def ids() -> dict[str, str]:
    """One of every row that holds money."""
    template = int(payout_id())
    board = int(board_id(template))
    db = TestingSessionLocal()
    try:
        user = TEST_USER_ID
        a, b = (crud.create_channel(db, schemas.ChannelCreate(name=n), user).id for n in ("A", "B"))
        bill = schemas.ExpenseCreate(name="e", amount=1, channel_id=a, payout_template_id=template)
        once = schemas.OneTimeExpenseCreate(
            name="o", amount=1, channel_id=a, payout_template_id=template, date=date(2026, 1, 1)
        )
        transfer = schemas.TransferCreate(
            payout_id=board, from_channel_id=a, to_channel_id=b, amount=1
        )
        goal = crud.create_goal(db, schemas.GoalCreate(name="g", target=10), user).id
        contribution = schemas.GoalContributionCreate(
            goal_id=goal, channel_id=a, payout_id=board, amount=1
        )
        found = {
            "template": template,
            "board": board,
            "a": a,
            "b": b,
            "goal": goal,
            "expense": crud.create_expense(db, bill, user).id,
            "once": crud.create_one_time_expense(db, once, user).id,
            "transfer": crud.create_transfer(db, transfer, user).id,
            "contribution": crud.create_goal_contribution(db, contribution, user).id,
            "credit": crud.create_credit_line(
                db, schemas.CreditLineCreate(name="c", limit=10), user
            ).id,
            "asset": crud.create_asset(db, schemas.AssetCreate(name="s", amount=1), user).id,
        }
    finally:
        db.close()
    return {k: str(v) for k, v in found.items()}


BILL = {"name": "x", "channel_id": "{a}", "payout_template_id": "{template}"}
ONCE = {**BILL, "date": "2026-01-01"}
TRANSFER = {"payout_id": "{board}", "from_channel_id": "{a}"}
CONTRIBUTION = {"goal_id": "{goal}", "channel_id": "{a}", "payout_id": "{board}"}
GOAL = {"name": "x", "months": "1"}


@pytest.mark.parametrize(
    "method,url,data,field",
    [
        ("patch", "/channels/{a}", {"name": "x", "color": "#000000"}, "current_amount"),
        ("post", "/payout-templates", {"payout_day": "3"}, "income_amount"),
        ("patch", "/payout-templates/{template}", {"payout_day": "3"}, "income_amount"),
        ("post", "/expenses", BILL, "amount"),
        ("patch", "/expenses/{expense}", BILL, "amount"),
        ("post", "/one-time-expenses", ONCE, "amount"),
        ("patch", "/one-time-expenses/{once}", ONCE, "amount"),
        ("post", "/transfers", {**TRANSFER, "to_channel_id": "{b}"}, "amount"),
        ("post", "/transfers", {**TRANSFER, "destination": "goal-{goal}"}, "amount"),
        ("patch", "/transfers/{transfer}", {}, "amount"),
        ("post", "/goal-contributions", CONTRIBUTION, "amount"),
        ("patch", "/goal-contributions/{contribution}", {}, "amount"),
        ("post", "/assets", {"name": "x"}, "amount"),
        ("patch", "/assets/{asset}", {"name": "x"}, "amount"),
        ("post", "/goals", GOAL, "target"),
        ("post", "/goals", {**GOAL, "target": "1"}, "allocated"),
        ("patch", "/goals/{goal}", {**GOAL, "allocated": "1"}, "target"),
        ("patch", "/goals/{goal}", {**GOAL, "target": "1"}, "allocated"),
        ("post", "/credit", {"name": "x"}, "limit"),
        ("post", "/credit", {"name": "x", "limit": "1"}, "used"),
        ("patch", "/credit/{credit}", {"name": "x", "used": "1"}, "limit"),
        ("patch", "/credit/{credit}", {"name": "x", "limit": "1"}, "used"),
    ],
)
def test_route_rejects_an_oversized_amount(
    client: TestClient,
    ids: dict[str, str],
    method: str,
    url: str,
    data: dict[str, str],
    field: str,
) -> None:
    before = _stored()
    form = {k: v.format(**ids) for k, v in data.items()} | {field: TOO_MUCH}

    response = client.request(method.upper(), url.format(**ids), data=form)

    assert response.status_code == 422
    assert response.json()["detail"].startswith(f"{field}: ")
    assert _stored() == before


@pytest.mark.parametrize("amount", ["-999999999999", "nan", "inf"])
def test_balance_is_bounded_both_ways(client: TestClient, ids: dict[str, str], amount: str) -> None:
    form = {"name": "x", "color": "#000000", "current_amount": amount}

    assert client.patch(f"/channels/{ids['a']}", data=form).status_code == 422


def test_the_largest_storable_amount_is_accepted(client: TestClient) -> None:
    response = client.post("/assets", data={"name": "x", "amount": str(MOST)})

    assert response.status_code == 200
    assert _stored()[-1] == [MOST]


def _canvas(ids: dict[str, str], transfers: list[float], funding: list[float]) -> dict:
    a, b, goal = int(ids["a"]), int(ids["b"]), int(ids["goal"])
    return {
        "transfers": [{"from_channel_id": a, "to_channel_id": b, "amount": n} for n in transfers],
        "goal_contributions": [{"channel_id": a, "goal_id": goal, "amount": n} for n in funding],
    }


@pytest.mark.parametrize("action", ["save", "preview"])
@pytest.mark.parametrize("transfers,funding", [([1e12], []), ([], [1e12])])
def test_canvas_rejects_an_oversized_amount(
    client: TestClient,
    ids: dict[str, str],
    action: str,
    transfers: list[float],
    funding: list[float],
) -> None:
    before = _stored()

    response = client.post(
        f"/cashflow/{ids['board']}/{action}", json=_canvas(ids, transfers, funding)
    )

    assert response.status_code == 422
    assert response.json()["detail"] == crud.AMOUNT_TOO_LARGE
    assert _stored() == before


# A goal's saved amount is a stored total, so parts that fit can still overflow it.


def test_canvas_save_rejects_an_oversized_goal_total(
    client: TestClient, ids: dict[str, str]
) -> None:
    before = _stored()

    response = client.post(f"/cashflow/{ids['board']}/save", json=_canvas(ids, [], [6e7, 6e7]))

    assert response.status_code == 422
    assert response.json()["detail"] == crud.AMOUNT_TOO_LARGE
    assert _stored() == before


@pytest.mark.parametrize(
    "method,url,data",
    [
        ("post", "/goal-contributions", CONTRIBUTION),
        ("patch", "/goal-contributions/{contribution}", {}),
    ],
)
def test_contribution_rejects_an_oversized_goal_total(
    client: TestClient, ids: dict[str, str], method: str, url: str, data: dict[str, str]
) -> None:
    form = {"name": "g", "target": "10", "months": "1", "allocated": "60000000"}
    assert client.patch(f"/goals/{ids['goal']}", data=form).status_code == 200
    before = _stored()

    response = client.request(
        method.upper(),
        url.format(**ids),
        data={k: v.format(**ids) for k, v in data.items()} | {"amount": "60000000"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == crud.AMOUNT_TOO_LARGE
    assert _stored() == before


def test_goal_edit_rejects_an_oversized_starting_amount(
    client: TestClient, ids: dict[str, str]
) -> None:
    goal = f"/goals/{ids['goal']}"
    contribution = f"/goal-contributions/{ids['contribution']}"
    form = {"name": "g", "target": "10", "months": "1", "allocated": "0"}
    assert client.patch(contribution, data={"amount": "60000000"}).status_code == 200
    # Leaves a negative starting amount, which makes room for more funding.
    assert client.patch(goal, data=form).status_code == 200
    assert client.patch(contribution, data={"amount": "99000000"}).status_code == 200
    more = {k: v.format(**ids) for k, v in CONTRIBUTION.items()} | {"amount": "50000000"}
    assert client.post("/goal-contributions", data=more).status_code == 200
    before = _stored()

    response = client.patch(goal, data=form)

    assert response.status_code == 422
    assert response.json()["detail"] == crud.AMOUNT_TOO_LARGE
    assert _stored() == before
