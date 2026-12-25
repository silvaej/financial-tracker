"""Phone layout of Overview, Calendar, Account and Admin (#276)."""

import html
import re
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import crud, models
from app.config import settings
from tests.conftest import TestingSessionLocal, payout_id

# Without the app shell, whose loading skeletons repeat the page's classes.
FRAGMENT = {"HX-Request": "true"}


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _entry(day: int, channels: list[str], goals: list[str] | None = None) -> dict:
    """Ids follow the names here; same-named items are covered separately."""
    goals = goals or []
    return {
        "payout_template": SimpleNamespace(payout_day=day),
        "warnings": {
            "unfunded_channels": channels,
            "unfunded_channel_ids": [sum(map(ord, name)) for name in channels],
            "underfunded_goals": goals,
            "underfunded_goal_ids": [sum(map(ord, name)) for name in goals],
        },
    }


def test_phone_warnings_split_every_payout_from_the_rest() -> None:
    entries = [_entry(15, ["GCash", "Maya"], ["Trip"]), _entry(30, ["GCash", "BPI"])]

    blocks = crud.phone_warnings(entries, board_count=2, template_count=2)

    assert [(b["red"], b["title"], b["detail"]) for b in blocks] == [
        (True, "GCash goes negative on every payout", ""),
        (True, "2 accounts go negative", "Maya (15th), BPI (30th)"),
        (False, "Trip isn't fully funded on the 15th", ""),
    ]


def test_phone_warnings_name_a_shared_day_once() -> None:
    blocks = crud.phone_warnings([_entry(15, ["GCash", "Maya"])], 2, 2)

    assert blocks[0]["title"] == "2 accounts go negative on the 15th"
    assert blocks[0]["detail"] == "GCash, Maya"


def test_phone_warnings_never_say_every_for_a_single_payout() -> None:
    blocks = crud.phone_warnings([_entry(15, ["GCash"])], 1, 1)

    assert blocks[0]["title"] == "GCash goes negative on the 15th"


def test_phone_warnings_need_a_board_for_every_template_to_say_every() -> None:
    entries = [_entry(5, ["GCash"]), _entry(15, ["GCash"])]

    blocks = crud.phone_warnings(entries, board_count=2, template_count=3)

    assert blocks[0]["title"] == "GCash goes negative on the 5th and 15th"


def test_overview_counts_templates_without_a_board_this_month(client: TestClient) -> None:
    client.post("/channels", data={"name": "Wallet", "color": "#123456"})
    client.patch("/payout-templates/count", data={"payouts_per_month": "3"})
    for day in (5, 15, 25):
        client.post("/payout-templates", data={"payout_day": str(day), "income_amount": "0"})
    client.post(
        "/expenses",
        data={"name": "Rent", "amount": "500", "channel_id": "1", "payout_template_id": "1"},
    )
    # Only the 5th and 15th have a board this month, whatever day it is run.
    with TestingSessionLocal() as db:
        for board in db.query(models.Payout):
            day = board.payout_template.payout_day
            if day == 25:
                db.delete(board)
            else:
                board.date = date.today().replace(day=day)
        db.commit()

    page = _text(client.get("/", headers=FRAGMENT).text)

    assert "Wallet goes negative on the 5th and 15th" in page
    assert "every payout" not in page


def test_overview_keeps_same_named_goals_apart(client: TestClient) -> None:
    client.post("/payout-templates", data={"payout_day": "28", "income_amount": "0"})
    for _ in range(2):
        client.post("/goals", data={"name": "Trip", "target": "100", "months": "1"})

    page = _text(client.get("/", headers=FRAGMENT).text)

    assert "2 goals aren't fully funded on the 28th Trip, Trip" in page


def test_overview_phone_pieces(client: TestClient) -> None:
    client.post("/channels", data={"name": "Bank", "color": "#123456"})
    client.post("/channels", data={"name": "Wallet", "color": "#123456"})
    client.post(
        "/expense-categories",
        data={"name": "Home", "color": "#123456"},
    )
    client.post(
        "/expenses",
        data={
            "name": "Rent",
            "amount": "500",
            "channel_id": "2",
            "category_id": "1",
            "payout_template_id": payout_id(),
            "due_day": str(date.today().day),
        },
    )

    page = client.get("/", headers=FRAGMENT).text

    assert f"Wallet · due {date.today().day}" in _text(page)
    assert "Wallet goes negative on the 28th" in _text(page)
    assert "legend-bar" in page


def test_calendar_cells_count_their_items_as_dots(client: TestClient) -> None:
    client.post("/channels", data={"name": "Bank", "color": "#123456"})
    for name in "ABCD":
        client.post(
            "/expenses",
            data={
                "name": name,
                "amount": "1",
                "channel_id": "1",
                "payout_template_id": payout_id(),
                "due_day": "10",
            },
        )

    page = client.get("/calendar?year=2031&month=3", headers=FRAGMENT).text
    cell = page.split('data-date="2031-03-10"')[1].split('data-date="2031-03-11"')[0]
    day = client.get("/calendar/day?year=2031&month=3&date=2031-03-10").text

    assert cell.count('class="cal-dot cal-dot-bill"') == 3
    assert ">+1</span>" in cell
    assert ", 4 items" in cell
    assert 'data-date="2031-03-10"' in day


def test_admin_lists_are_segments_with_key_details_on_the_card(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")
    client.post("/admin/signup-keys", data={"max_uses": "3"})

    page = client.get("/admin", headers=FRAGMENT).text

    for segment in ("users", "keys", "orphans"):
        assert f'data-segment="{segment}"' in page
        assert f'data-segment-panel="{segment}"' in page
    assert "0/3 uses · never expires" in _text(page)


def test_account_palette_can_stand_apart_from_preferences(client: TestClient) -> None:
    page = client.get("/account", headers=FRAGMENT).text

    # The phone draws these as two cards, so they can't nest.
    main = page.split('<div class="account-prefs-main">')[1].split("account-palette")[0]
    assert "profile-form" in main
    assert main.count("<div") == main.count("</div>")
    assert "account-palette" in page
