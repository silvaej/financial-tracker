"""Cash Flow's phone list and the fixes it depends on (#276)."""

import html
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id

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


def _placed(board: int) -> tuple[dict[int, tuple[float, float]], set[int]]:
    with TestingSessionLocal() as db:
        return (
            {
                p.channel_id: (p.x, p.y)
                for p in crud.list_channel_placements(db, board, TEST_USER_ID)
            },
            {p.goal_id for p in crud.list_goal_placements(db, board, TEST_USER_ID)},
        )


def _desktop_save(client: TestClient, board: int) -> None:
    """Saves the board untouched, sending what static/js/cashflow.js would
    build from the rendered canvas: only edges it drew, between nodes on it."""
    page = client.get("/cashflow", headers=FRAGMENT).text
    canvas = page.split(f'<div class="canvas" data-payout-id="{board}">', 1)[1]
    canvas = canvas.split('class="canvas-save-bar"', 1)[0]
    nodes: dict[str, bool] = {}
    for tag in re.findall(r'<div class="canvas-node [^>]*>', canvas):
        node = re.search(r'data-node-id="([\w-]+)"', tag)
        assert node is not None
        nodes[node[1]] = "data-auto-attached" in tag

    with TestingSessionLocal() as db:
        amounts = {
            f"transfer-{t.id}": float(t.amount)
            for t in crud.list_transfers(db, board, TEST_USER_ID)
        }
        amounts |= {
            f"goal-contribution-{c.id}": float(c.amount)
            for c in crud.list_goal_contributions(db, board, TEST_USER_ID)
        }

    payload: dict[str, list[dict[str, float]]] = {
        "channel_placements": [],
        "goal_placements": [],
        "transfers": [],
        "goal_contributions": [],
    }
    for node_id, auto_attached in nodes.items():
        kind, number = node_id.split("-")
        if kind != "expense" and not auto_attached:
            payload[f"{kind}_placements"].append({f"{kind}_id": int(number), "x": 0, "y": 0})
    edges = re.findall(r'data-edge-id="([\w-]+)" data-from="([\w-]+)" data-to="([\w-]+)"', canvas)
    for edge, source, target in edges:
        if source not in nodes or target not in nodes:
            continue
        kind, number = target.split("-")
        source_id = int(source.split("-")[1])
        if kind == "goal":
            payload["goal_contributions"].append(
                {"channel_id": source_id, "goal_id": int(number), "amount": amounts[edge]}
            )
        else:
            payload["transfers"].append(
                {
                    "from_channel_id": source_id,
                    "to_channel_id": int(number),
                    "amount": amounts[edge],
                }
            )

    response = client.post(f"/cashflow/{board}/save", json=payload)
    assert response.status_code == 200, response.text


def test_desktop_save_keeps_a_transfer_added_off_the_canvas(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    board = _board(client)
    _add(client, board, a, f"channel-{b}")

    assert set(_placed(board)[0]) == {a, b}
    _desktop_save(client, board)

    assert _saved(board)[0] == {(a, b, 100.0)}


@pytest.mark.parametrize("goal_channel", [None, "source", "other"])
def test_desktop_save_keeps_goal_funding_added_off_the_canvas(
    client: TestClient, goal_channel: str | None
) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    channel: int | str = {"source": a, "other": b}.get(goal_channel or "", "")
    goal = _goal(client, "Trip", channel)
    board = _board(client)
    _add(client, board, a, f"goal-{goal}")

    channels, goals = _placed(board)
    # The goal's own channel is never put on the board with nothing to connect
    # it, which would block the canvas from saving.
    assert set(channels) == {a}
    assert goals == (set() if goal_channel == "source" else {goal})
    _desktop_save(client, board)

    assert _saved(board)[1] == {(a, goal, 100.0)}


def test_goal_with_an_off_board_channel_draws_once(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip", b)
    board = _board(client)
    page = _add(client, board, a, f"goal-{goal}")
    assert page.count(f'data-node-id="goal-{goal}"') == 1

    # Once its channel joins the board, it sits under that channel instead.
    page = _add(client, board, a, f"channel-{b}")
    assert page.count(f'data-node-id="goal-{goal}"\n') == 1
    assert 'data-auto-attached="true"' in page
    _desktop_save(client, board)

    assert _saved(board) == ({(a, b, 100.0)}, {(a, goal, 100.0)})


def test_adding_leaves_placed_nodes_where_they_are(client: TestClient) -> None:
    a, b, c = (_channel(client, name) for name in "ABC")
    board = _board(client)
    client.patch(f"/channels/{a}/placement", data={"payout_id": str(board), "x": "36", "y": "36"})
    _add(client, board, a, f"channel-{b}")
    _add(client, board, a, f"channel-{c}")

    channels = _placed(board)[0]
    assert channels[a] == (36, 36)
    assert len(set(channels.values())) == 3


def test_removing_also_takes_off_nodes_left_unconnected(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip")
    board = _board(client)
    _add(client, board, a, f"channel-{b}")
    _add(client, board, a, f"goal-{goal}")
    with TestingSessionLocal() as db:
        transfer = crud.list_transfers(db, board, TEST_USER_ID)[0].id
        contribution = crud.list_goal_contributions(db, board, TEST_USER_ID)[0].id

    client.delete(f"/transfers/{transfer}")
    assert set(_placed(board)[0]) == {a}
    _desktop_save(client, board)

    with TestingSessionLocal() as db:
        contribution = crud.list_goal_contributions(db, board, TEST_USER_ID)[0].id
    client.delete(f"/goal-contributions/{contribution}")
    assert _placed(board) == ({}, set())


def test_edits_stay_on_the_boards_month(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip")
    template = int(payout_id())
    year = date.today().year + 1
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


def _phone_panels(page: str) -> list[str]:
    """Each payout's phone list as plain text."""
    panels = re.findall(
        r'data-segment-group="cashflow"(.*?)<div class="section max-md:hidden">', page, re.S
    )
    return [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", p)).split()) for p in panels]


def test_phone_list_shows_balances_and_transfers(client: TestClient) -> None:
    a, b = _channel(client, "Payroll"), _channel(client, "Wallet")
    _channel(client, "Idle")
    client.post(
        "/payout-templates",
        data={"payout_day": "15", "income_amount": "500", "receiving_channel_id": str(a)},
    )
    goal = _goal(client, "Trip")
    board = _board(client)
    _add(client, board, a, f"channel-{b}", "200")
    page = _add(client, board, a, f"goal-{goal}", "50")

    (panel,) = _phone_panels(page)
    balances = panel.split("After this payout", 1)[1].split("Transfers", 1)[0]
    # Lowest first, and a channel nothing touches is left out.
    assert balances.index("Wallet ₱200.00 ₱200.00 in · ₱0.00 out") < balances.index(
        "Payroll ₱250.00 ₱500.00 in · ₱250.00 out"
    )
    assert "Idle" not in balances
    assert "Wallet from Payroll ₱200.00" in panel
    assert "Trip from Payroll · goal ₱50.00" in panel
    assert "Trip isn't fully funded this payout" in panel


def test_phone_warnings_say_every_payout_only_when_true(client: TestClient) -> None:
    a, b = _channel(client, "Always"), _channel(client, "Once")
    with TestingSessionLocal() as db:
        user = db.get(models.User, TEST_USER_ID)
        assert user is not None
        crud.update_payouts_per_month(db, user, 2)
    for day in ("5", "20"):
        client.post("/payout-templates", data={"payout_day": day})
    page = client.get("/cashflow", headers=FRAGMENT).text
    first, second = [int(i) for i in re.findall(r'data-payout-id="(\d+)"', page)]
    c = _channel(client, "Sink")
    _add(client, first, a, f"channel-{c}", "10")
    _add(client, second, b, f"channel-{c}", "10")

    early, late = _phone_panels(client.get("/cashflow", headers=FRAGMENT).text)

    # Short on the 5th and still short on the 20th, which carries it over.
    assert "Always is short on every payout" in early
    assert "Once is short" not in early
    assert "Always is short on every payout" in late
    assert "Once is short this payout" in late


def test_phone_list_and_canvas_swap_at_the_breakpoint(client: TestClient) -> None:
    _channel(client, "A")
    _board(client)

    page = client.get("/cashflow", headers=FRAGMENT).text

    assert 'data-segments="cashflow"' in page
    assert 'data-sheet-title="Add transfer"' in page
    assert '<div class="section max-md:hidden">' in page
    assert "data-sheet-backdrop" in page
