"""Phone layout of Overview, Calendar, Account and Admin (#276)."""

import html
import re
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import crud
from app.config import settings
from tests.conftest import payout_id, today

# Without the app shell, whose loading skeletons repeat the page's classes.
FRAGMENT = {"HX-Request": "true"}


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _entry(day: int, channels: list[str], goals: list[str] | None = None) -> dict:
    """Ids follow the names here; same-named items are covered separately."""
    goals = goals or []
    return {
        "payout_template": SimpleNamespace(payout_day=day),
        "date": date(2026, 9, day),
        "warnings": {
            "unfunded_channels": channels,
            "unfunded_channel_ids": [sum(map(ord, name)) for name in channels],
            "underfunded_goals": goals,
            "underfunded_goal_ids": [sum(map(ord, name)) for name in goals],
        },
    }


def test_phone_warnings_sum_up_accounts_then_goals() -> None:
    entries = [_entry(15, ["GCash", "Maya"], ["Trip"]), _entry(30, ["GCash", "BPI"])]

    blocks = crud.phone_warnings(entries, date(2026, 9, 20))

    assert [(b["red"], b["title"], b["detail"]) for b in blocks] == [
        (True, "3 accounts go negative this month", "GCash, Maya, BPI"),
        (False, "Trip isn't fully funded on every payout", ""),
    ]


def test_phone_warnings_name_another_month() -> None:
    blocks = crud.phone_warnings([_entry(15, ["GCash"])], date(2026, 10, 1))

    assert blocks[0]["title"] == "GCash goes negative in September"
    assert blocks[0]["detail"] == ""


def test_overview_keeps_same_named_goals_apart(client: TestClient) -> None:
    client.post("/payout-templates", data={"payout_day": "28", "income_amount": "0"})
    for _ in range(2):
        client.post("/goals", data={"name": "Trip", "target": "100", "months": "1"})

    page = _text(client.get("/", headers=FRAGMENT).text)

    assert "2 goals aren't fully funded on every payout Trip, Trip" in page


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
            "due_day": str(today().day),
        },
    )

    page = client.get("/", headers=FRAGMENT).text

    assert f"Wallet · due {today().day}" in _text(page)
    # No September board has been opened yet, so the warning names its month.
    assert "Wallet goes negative in August" in _text(page)
    assert "ov-split-bar" in page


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

    assert cell.count('class="cal-dot cal-dot-due"') == 3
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
