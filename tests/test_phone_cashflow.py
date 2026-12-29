"""Cash Flow's phone list and the fixes it depends on (#276)."""

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id, today

# Without the app shell, whose loading skeletons repeat page text.
FRAGMENT = {"HX-Request": "true"}


def _channel(client: TestClient, name: str) -> int:
    client.post("/channels", data={"name": name, "color": "#123456"})
    with TestingSessionLocal() as db:
        return next(c.id for c in crud.list_channels(db, TEST_USER_ID) if c.name == name)


def _goal(client: TestClient, name: str, channel_id: int | str = "") -> int:
    client.post(
        "/goals",
        data={"name": name, "target": "1000", "months": "1", "channel_id": str(channel_id)},
    )
    with TestingSessionLocal() as db:
        return next(g.id for g in crud.list_goals(db, TEST_USER_ID) if g.name == name)


def _board(client: TestClient) -> int:
    """This month's board."""
    payout_id()
    page = client.get("/cashflow", headers=FRAGMENT).text
    found = re.search(r'data-payout-id="(\d+)"', page)
    assert found is not None
    return int(found[1])


def _add(client: TestClient, board: int, source: int, destination: str, amount: str = "100") -> str:
    response = client.post(
        "/transfers",
        data={
            "payout_id": str(board),
            "from_channel_id": str(source),
            "destination": destination,
            "amount": amount,
        },
    )
    assert response.status_code == 200
    return response.text


def _saved(board: int) -> tuple[set[tuple[int, int, float]], set[tuple[int, int, float]]]:
    with TestingSessionLocal() as db:
        transfers = crud.list_transfers(db, board, TEST_USER_ID)
        contributions = crud.list_goal_contributions(db, board, TEST_USER_ID)
        return (
            {(t.from_channel_id, t.to_channel_id, float(t.amount)) for t in transfers},
            {(c.channel_id, c.goal_id, float(c.amount)) for c in contributions},
        )


def test_edit_sheet_shows_two_decimals(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    board = _board(client)

    page = _add(client, board, a, f"channel-{b}", "250")

    assert 'value="250.00"' in page
    assert f'data-return-focus="#add-move-{board}-trigger"' in page


def test_edits_stay_on_the_boards_month(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip")
    template = int(payout_id())
    year = today().year + 1
    client.get(f"/cashflow?year={year}&month=3")
    with TestingSessionLocal() as db:
        board = db.scalars(
            select(models.Payout.id).where(
                models.Payout.payout_template_id == template,
                models.Payout.date >= date(year, 3, 1),
            )
        ).one()
    heading = f'<span class="month-nav-label">March {year}</span>'

    assert heading in _add(client, board, a, f"channel-{b}")
    assert heading in _add(client, board, a, f"goal-{goal}")
    created = client.post(
        "/goal-contributions",
        data={"goal_id": str(goal), "channel_id": str(a), "payout_id": str(board), "amount": "5"},
    )
    assert heading in created.text
    with TestingSessionLocal() as db:
        transfer = crud.list_transfers(db, board, TEST_USER_ID)[0].id
        contribution = crud.list_goal_contributions(db, board, TEST_USER_ID)[0].id

    for url in (f"/transfers/{transfer}", f"/goal-contributions/{contribution}"):
        assert heading in client.patch(url, data={"amount": "7"}).text
        assert heading in client.delete(url).text


@pytest.mark.parametrize("destination", ["", "goal-", "bank-1", "same"])
def test_add_refuses_a_bad_destination(client: TestClient, destination: str) -> None:
    a = _channel(client, "A")
    board = _board(client)

    response = client.post(
        "/transfers",
        data={
            "payout_id": str(board),
            "from_channel_id": str(a),
            "destination": f"channel-{a}" if destination == "same" else destination,
            "amount": "1",
        },
    )

    assert response.status_code == 422
    assert _saved(board) == (set(), set())
