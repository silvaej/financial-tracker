"""Cash Flow's phone list and the fixes it depends on (#276)."""

import html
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


def _placed(board: int) -> tuple[dict[int, tuple[float, float]], set[int]]:
    with TestingSessionLocal() as db:
        return (
            {
                p.channel_id: (p.x, p.y)
                for p in crud.list_channel_placements(db, board, TEST_USER_ID)
            },
            {p.goal_id for p in crud.list_goal_placements(db, board, TEST_USER_ID)},
        )


def _canvas(client: TestClient, board: int) -> str:
    page = client.get("/cashflow", headers=FRAGMENT).text
    canvas = page.split(f'<div class="canvas" data-payout-id="{board}">', 1)[1]
    return canvas.split('class="canvas-save-bar"', 1)[0]


def _nodes(canvas: str) -> dict[str, tuple[float, float, bool]]:
    """Each drawn node's x, y and whether it is auto-attached to a channel."""
    nodes: dict[str, tuple[float, float, bool]] = {}
    for tag in re.findall(r'<div class="canvas-node [^>]*>', canvas):
        node = re.search(r'data-node-id="([\w-]+)"', tag)
        x = re.search(r'data-x="([\d.]+)"', tag)
        y = re.search(r'data-y="([\d.]+)"', tag)
        assert node and x and y
        assert node[1] not in nodes, f"{node[1]} drawn twice"
        nodes[node[1]] = (float(x[1]), float(y[1]), "data-auto-attached" in tag)
    return nodes


def _desktop_save(client: TestClient, board: int) -> None:
    """Loads the board and saves it untouched, sending what buildCanvasPayload
    in static/js/cashflow.js would: a placement per node that isn't derived,
    and a row per drawn edge, with the amount in that edge's label."""
    canvas = _canvas(client, board)
    nodes = _nodes(canvas)
    amounts = dict(
        re.findall(
            r'<div class="canvas-edge-label"\s+data-edge-id="([\w-]+)".*?value="([\d.]+)"',
            canvas,
            re.S,
        )
    )
    payload: dict[str, list[dict[str, float]]] = {
        "channel_placements": [],
        "goal_placements": [],
        "transfers": [],
        "goal_contributions": [],
    }
    for node_id, (x, y, auto_attached) in nodes.items():
        kind, number = node_id.split("-")
        if kind != "expense" and not auto_attached:
            payload[f"{kind}_placements"].append({f"{kind}_id": int(number), "x": x, "y": y})
    edges = re.findall(r'data-edge-id="([\w-]+)" data-from="([\w-]+)" data-to="([\w-]+)"', canvas)
    for edge, source, target in edges:
        if edge.startswith("expense-"):
            continue
        # An edge to a node that isn't there would be invisible on the canvas.
        assert source in nodes and target in nodes, (edge, source, target)
        kind, number = target.split("-")
        source_id = int(source.split("-")[1])
        amount = float(amounts[edge])
        if kind == "goal":
            payload["goal_contributions"].append(
                {"channel_id": source_id, "goal_id": int(number), "amount": amount}
            )
        else:
            payload["transfers"].append(
                {"from_channel_id": source_id, "to_channel_id": int(number), "amount": amount}
            )

    response = client.post(f"/cashflow/{board}/save", json=payload)
    assert response.status_code == 200, response.text


def _remove_transfer(client: TestClient, board: int, source: int, destination: int) -> None:
    with TestingSessionLocal() as db:
        (found,) = [
            t.id
            for t in crud.list_transfers(db, board, TEST_USER_ID)
            if (t.from_channel_id, t.to_channel_id) == (source, destination)
        ]
    assert client.delete(f"/transfers/{found}").status_code == 200


def _stored_transfer(board: int, source: int, destination: int) -> None:
    """A transfer with no placements, as data from before this change has."""
    with TestingSessionLocal() as db:
        db.add(
            models.Transfer(
                payout_id=board,
                from_channel_id=source,
                to_channel_id=destination,
                amount=100,
                user_id=TEST_USER_ID,
            )
        )
        db.commit()


def test_desktop_save_keeps_a_transfer_added_off_the_canvas(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    board = _board(client)
    _add(client, board, a, f"channel-{b}")

    _desktop_save(client, board)

    assert _saved(board)[0] == {(a, b, 100.0)}
    assert set(_placed(board)[0]) == {a, b}


@pytest.mark.parametrize("goal_channel", [None, "source", "other"])
def test_desktop_save_keeps_goal_funding_added_off_the_canvas(
    client: TestClient, goal_channel: str | None
) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    channel: int | str = {"source": a, "other": b}.get(goal_channel or "", "")
    goal = _goal(client, "Trip", channel)
    board = _board(client)
    _add(client, board, a, f"goal-{goal}")

    _desktop_save(client, board)

    assert _saved(board)[1] == {(a, goal, 100.0)}
    # The goal's own channel is never put on the board with nothing to connect
    # it, which would block the canvas from saving.
    assert set(_placed(board)[0]) == {a}


def test_save_keeps_funding_after_the_goals_channel_loses_its_transfer(
    client: TestClient,
) -> None:
    bpi, long, gcash = (_channel(client, name) for name in ("BPI", "Long", "GCash"))
    goal = _goal(client, "Emergency Fund", long)
    board = _board(client)
    _add(client, board, bpi, f"channel-{long}")
    _add(client, board, gcash, f"goal-{goal}")
    _add(client, board, gcash, f"channel-{bpi}")
    _remove_transfer(client, board, bpi, long)

    _desktop_save(client, board)

    assert _saved(board) == ({(gcash, bpi, 100.0)}, {(gcash, goal, 100.0)})


def test_save_keeps_other_funding_after_removing_a_goals_funding(client: TestClient) -> None:
    b, c = _channel(client, "B"), _channel(client, "C")
    first, second = _goal(client, "First"), _goal(client, "Second", b)
    board = _board(client)
    _add(client, board, b, f"goal-{first}")
    _add(client, board, c, f"goal-{second}")
    with TestingSessionLocal() as db:
        (found,) = [
            row.id
            for row in crud.list_goal_contributions(db, board, TEST_USER_ID)
            if row.goal_id == first
        ]
    client.delete(f"/goal-contributions/{found}")

    _desktop_save(client, board)

    assert _saved(board)[1] == {(c, second, 100.0)}


def test_save_keeps_transfers_that_had_no_placements(client: TestClient) -> None:
    a, b, c = (_channel(client, name) for name in "ABC")
    board = _board(client)
    _stored_transfer(board, a, b)
    _stored_transfer(board, b, c)
    _add(client, board, a, f"channel-{c}")

    _desktop_save(client, board)

    assert _saved(board)[0] == {(a, b, 100.0), (b, c, 100.0), (a, c, 100.0)}


@pytest.mark.parametrize("moved_to", ["other", "none"])
def test_save_keeps_funding_after_the_goal_changes_channel(
    client: TestClient, moved_to: str
) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip", a)
    board = _board(client)
    # Funded and saved on the canvas, the goal under its own channel.
    _add(client, board, a, f"goal-{goal}")
    _desktop_save(client, board)
    updated = client.patch(
        f"/goals/{goal}",
        data={
            "name": "Trip",
            "target": "1000",
            "months": "1",
            "allocated": "100",
            "channel_id": str(b) if moved_to == "other" else "",
        },
    )
    assert updated.status_code == 200

    _desktop_save(client, board)

    assert _saved(board)[1] == {(a, goal, 100.0)}


def test_goal_with_an_off_board_channel_draws_once(client: TestClient) -> None:
    a, b = _channel(client, "A"), _channel(client, "B")
    goal = _goal(client, "Trip", b)
    board = _board(client)
    _add(client, board, a, f"goal-{goal}")
    assert _nodes(_canvas(client, board))[f"goal-{goal}"][2] is False

    # Once its channel joins the board, it sits under that channel instead.
    _add(client, board, a, f"channel-{b}")
    assert _nodes(_canvas(client, board))[f"goal-{goal}"][2] is True
    _desktop_save(client, board)

    assert _saved(board) == ({(a, b, 100.0)}, {(a, goal, 100.0)})


def test_unplaced_nodes_are_drawn_clear_of_placed_ones(client: TestClient) -> None:
    a, b, c = (_channel(client, name) for name in "ABC")
    board = _board(client)
    placed = client.patch(f"/channels/{a}/placement", json={"payout_id": board, "x": 356, "y": 36})
    assert placed.status_code == 204
    _add(client, board, a, f"channel-{b}")
    _add(client, board, a, f"channel-{c}")

    nodes = _nodes(_canvas(client, board))

    positions = [(x, y) for x, y, _ in nodes.values()]
    assert nodes[f"channel-{a}"][:2] == (356, 36)
    assert len(set(positions)) == 3
    # Drawing them stores nothing.
    assert set(_placed(board)[0]) == {a}


def test_removing_on_the_phone_leaves_the_saved_layout_alone(client: TestClient) -> None:
    a, b, c = (_channel(client, name) for name in "ABC")
    board = _board(client)
    _add(client, board, a, f"channel-{b}")
    _desktop_save(client, board)
    layout = _placed(board)

    _remove_transfer(client, board, a, b)
    assert _placed(board) == layout
    # A node that was only ever drawn for its transfer goes with it.
    _add(client, board, a, f"channel-{c}")
    _remove_transfer(client, board, a, c)
    assert f"channel-{c}" not in _nodes(_canvas(client, board))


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
        # Day 1, so the first board is in the month the page is rendered for.
        data={"payout_day": "1", "income_amount": "500", "receiving_channel_id": str(a)},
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
