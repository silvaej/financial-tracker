"""Adding and editing happens inside the table, the same way on every table (#283)."""

import re

import pytest
from fastapi.testclient import TestClient

from tests.conftest import payout_id

PAGES = {
    "/expenses": ["channel", "payout-template", "category", "expense", "one-time-expense"],
    "/goals": ["goal"],
    "/credit": ["credit"],
    "/assets": ["asset"],
}


@pytest.mark.parametrize(("url", "slugs"), PAGES.items())
def test_every_table_adds_in_the_table(client: TestClient, url: str, slugs: list[str]) -> None:
    page = client.get(url).text.split('id="page-skeleton-overlay"')[0]
    tables = re.findall(r"<table.*?</table>", page, re.S)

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
