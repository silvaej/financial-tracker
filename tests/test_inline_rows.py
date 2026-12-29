"""Adding and editing happens inside the table, the same way on every table (#283)."""

import re

import pytest
from fastapi.testclient import TestClient

from app import models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id

PAGES = {
    "/expenses": ["channel", "payout-template", "category", "expense", "one-time-expense"],
    "/goals": ["goal"],
    "/credit": ["credit"],
    "/assets": ["asset"],
}


@pytest.mark.parametrize(("url", "slugs"), PAGES.items())
def test_every_table_adds_in_the_table(client: TestClient, url: str, slugs: list[str]) -> None:
    page = client.get(url).text.split('id="page-skeleton-overlay"')[0]
    # A channel's balance is edited, never added, on Assets.
    tables = [t for t in re.findall(r"<table.*?</table>", page, re.S) if ">Balance</th>" not in t]

    assert len(tables) == len(slugs)
    for slug, table in zip(slugs, tables, strict=True):
        assert f'id="add-{slug}-trigger"' in table
        assert f'id="add-{slug}-row"' in table
        assert f'form="add-{slug}-form"' in table
        assert re.search(rf'form="add-{slug}-form"[^>]*aria-label="Add"', table)
        # Icons only: no "Add"/"Save"/"Cancel" text buttons.
        assert not re.search(r">\s*(Add|Save|Cancel)\s*</button>", table)


@pytest.mark.parametrize("paid", [True, False])
def test_new_expense_can_start_paid(client: TestClient, signed_in: None, paid: bool) -> None:
    client.post("/channels", data={"name": "Bank", "color": "#123456"})
    client.post(
        "/payout-templates",
        data={"payout_day": "28", "income_amount": "500", "receiving_channel_id": "1"},
    )
    data = {"name": "Rent", "amount": "100", "channel_id": "1", "payout_template_id": payout_id()}
    if paid:
        data["paid"] = "on"

    page = client.post("/expenses", data=data).text

    assert f'data-f-payment="{"paid" if paid else "unpaid"}"' in page


def _row_tag(page: str, row_id: str) -> str:
    match = re.search(rf'<tr id="{row_id}"[^>]*>', page)
    assert match
    return match.group(0)


def test_phone_sheets_skip_only_the_setup_step_row(client: TestClient) -> None:
    db = TestingSessionLocal()
    db.get_one(models.User, TEST_USER_ID).onboarding_completed_at = None
    db.commit()
    db.close()

    page = client.get("/expenses").text

    assert "data-inline" in _row_tag(page, "add-channel-row")
    for slug in ["payout-template", "expense", "category", "one-time-expense"]:
        row = _row_tag(page, f"add-{slug}-row")
        assert "data-sheet-title=" in row
        assert "data-inline" not in row


def test_edit_sheet_extras_and_full_payout_bar(client: TestClient) -> None:
    client.post("/channels", data={"name": "Bank", "color": "#123456"})
    payout = payout_id()
    client.post(
        "/expenses",
        data={"name": "Rent", "amount": "100", "channel_id": "1", "payout_template_id": payout},
    )

    page = client.get("/expenses").text

    assert 'data-sheet-title="Edit recurring expense"' in page
    assert re.search(r'class="ed-link sheet-only"[^>]*hx-patch="/expenses/1/active"', page)
    assert "1 of 1 payouts configured" in page
