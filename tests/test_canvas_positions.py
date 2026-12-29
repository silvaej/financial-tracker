import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import crud, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal

FRAGMENT = {"HX-Request": "true"}


@pytest.fixture
def board() -> dict[str, int]:
    """A September board (15th) with two channels, one bill on the first and a
    goal with no channel."""
    with TestingSessionLocal() as db:
        a = models.Channel(user_id=TEST_USER_ID, name="A", color="#8a8a8a")
        b = models.Channel(user_id=TEST_USER_ID, name="B", color="#8a8a8a")
        goal = models.Goal(user_id=TEST_USER_ID, name="Trip", target=100, months=1)
        db.add_all([a, b, goal])
        db.flush()
        template = models.PayoutTemplate(user_id=TEST_USER_ID, payout_day=15, income_amount=100)
        db.add(template)
        db.flush()
        db.add(
            models.Expense(
                user_id=TEST_USER_ID,
                name="Rent",
                amount=5,
                channel_id=a.id,
                payout_template_id=template.id,
            )
        )
        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 9)
        db.commit()
        payout = crud.list_payouts(db, TEST_USER_ID)[0]
        return {"board": payout.id, "a": a.id, "b": b.id, "goal": goal.id}


def _payload(
    ids: dict[str, int], a: dict[str, Any], b: dict[str, Any], goal: dict[str, Any]
) -> Any:
    return {
        "channel_placements": [{"channel_id": ids["a"], **a}, {"channel_id": ids["b"], **b}],
        "goal_placements": [{"goal_id": ids["goal"], **goal}],
        "transfers": [{"from_channel_id": ids["a"], "to_channel_id": ids["b"], "amount": 10}],
        "goal_contributions": [{"channel_id": ids["b"], "goal_id": ids["goal"], "amount": 10}],
    }


def _save(client: TestClient, ids: dict[str, int], payload: Any) -> str:
    response = client.post(f"/cashflow/{ids['board']}/save", json=payload)
    assert response.status_code == 200, response.text
    return response.text


def _card(page: str, node_id: str) -> str:
    match = re.search(rf'<div class="canvas-node [^>]*data-node-id="{node_id}"[^>]*>', page)
    assert match is not None, node_id
    return match.group(0)


def _spot(page: str, node_id: str) -> tuple[float, float]:
    tag = _card(page, node_id)
    x = re.search(r'data-x="([\d.]+)"', tag)
    y = re.search(r'data-y="([\d.]+)"', tag)
    assert x and y
    return float(x[1]), float(y[1])


def test_save_keeps_the_submitted_positions(client: TestClient, board: dict[str, int]) -> None:
    payload = _payload(
        board,
        {"x": 500.25, "y": 0, "expense_x": 12.5, "expense_y": 640},
        {"x": 0, "y": 0},
        {"x": 77.7, "y": 310},
    )
    for _ in range(2):
        _save(client, board, payload)
        page = client.get("/cashflow", headers=FRAGMENT).text
        assert _spot(page, f"channel-{board['a']}") == (500.25, 0)
        assert _spot(page, f"channel-{board['b']}") == (0, 0)
        assert _spot(page, f"goal-{board['goal']}") == (77.7, 310)
        assert _spot(page, f"expense-{board['a']}") == (12.5, 640)
        assert 'data-manually-positioned="true"' in _card(page, f"expense-{board['a']}")
        for node_id in (f"channel-{board['a']}", f"goal-{board['goal']}"):
            assert 'data-saved="true"' in _card(page, node_id)


def test_an_expenses_card_never_dragged_follows_its_channel(
    client: TestClient, board: dict[str, int]
) -> None:
    page = _save(
        client,
        board,
        _payload(board, {"x": 200, "y": 90}, {"x": 500, "y": 90}, {"x": 800, "y": 90}),
    )
    assert _spot(page, f"expense-{board['a']}") == (200, 90)
    assert "data-manually-positioned" not in _card(page, f"expense-{board['a']}")


def test_cards_sent_without_a_position_are_laid_out_apart(
    client: TestClient, board: dict[str, int]
) -> None:
    page = _save(client, board, _payload(board, {}, {}, {}))
    ids = (f"channel-{board['a']}", f"channel-{board['b']}", f"goal-{board['goal']}")
    assert len({_spot(page, node_id) for node_id in ids}) == 3
    # Laid out by the server, so the browser may still nudge them.
    assert not any("data-saved" in _card(page, node_id) for node_id in ids)


def test_a_card_sent_without_a_position_keeps_its_stored_one(
    client: TestClient, board: dict[str, int]
) -> None:
    _save(client, board, _payload(board, {"x": 36, "y": 36}, {"x": 9, "y": 8}, {"x": 5, "y": 400}))
    # A new card laid out where a saved one sits moves out of its way.
    page = _save(client, board, _payload(board, {}, {}, {"x": 5, "y": 400}))
    assert _spot(page, f"channel-{board['a']}") == (36, 36)
    assert _spot(page, f"channel-{board['b']}") == (9, 8)
    assert 'data-saved="true"' in _card(page, f"channel-{board['b']}")


def test_a_later_board_copies_the_saved_positions(
    client: TestClient, board: dict[str, int]
) -> None:
    _save(
        client,
        board,
        _payload(
            board,
            {"x": 111, "y": 222, "expense_x": 33, "expense_y": 44},
            {"x": 555, "y": 66},
            {"x": 777, "y": 88},
        ),
    )
    page = client.get("/cashflow?year=2026&month=10", headers=FRAGMENT).text
    assert _spot(page, f"channel-{board['a']}") == (111, 222)
    assert _spot(page, f"goal-{board['goal']}") == (777, 88)
    assert _spot(page, f"expense-{board['a']}") == (33, 44)
    assert 'data-saved="true"' in _card(page, f"channel-{board['b']}")


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e400", "1e12", '"left"'])
@pytest.mark.parametrize("field", ["x", "expense_y"])
def test_a_bad_coordinate_is_rejected(
    client: TestClient, board: dict[str, int], field: str, bad: str
) -> None:
    body = f'{{"channel_placements": [{{"channel_id": {board["a"]}, "{field}": {bad}}}]}}'
    for action in ("save", "preview"):
        response = client.post(
            f"/cashflow/{board['board']}/{action}",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422
        assert isinstance(response.json()["detail"], str)
