"""Channel and category fields (#286): a new channel's actual balance, the
randomize button and the badges in name fields and dropdowns."""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id


def _channels() -> list[models.Channel]:
    with TestingSessionLocal() as db:
        return list(db.scalars(select(models.Channel).order_by(models.Channel.id)))


@pytest.mark.parametrize(
    "typed,stored",
    [("1,234.50", 1234.5), ("-1,000", -1000.0), ("", 0.0), ("99,999,999.99", 99_999_999.99)],
)
def test_new_channel_takes_an_actual_balance(client: TestClient, typed: str, stored: float) -> None:
    response = client.post("/channels", data={"name": "BPI", "current_amount": typed})

    assert response.status_code == 200
    [channel] = _channels()
    assert float(channel.current_amount) == stored
    assert channel.user_id == TEST_USER_ID


@pytest.mark.parametrize("typed", ["1,5", "1e5", "12.999", "nan", "100,000,000"])
def test_bad_balance_creates_no_channel(client: TestClient, typed: str) -> None:
    response = client.post("/channels", data={"name": "BPI", "current_amount": typed})

    assert response.status_code == 422
    assert _channels() == []


def test_add_channel_row_has_a_balance_field(client: TestClient) -> None:
    html = client.get("/expenses").text
    row = html.split('id="add-channel-row"')[1].split("</tr>")[0]

    field = re.search(r'<input[^>]*name="current_amount"[^>]*>', row)
    assert field is not None
    assert 'form="add-channel-form"' in field[0]
    assert "data-money" in field[0] and "data-negative" in field[0]


def test_randomize_sits_beside_every_color_swatch(client: TestClient) -> None:
    client.post("/channels", data={"name": "BPI"})
    client.post("/expense-categories", data={"name": "Food"})

    html = client.get("/expenses").text

    # Add and edit, for a channel and for a category.
    assert html.count('type="color"') == 4
    assert html.count('aria-label="Randomize color"') == 4
    # Swatches are named, not read out as hex codes.
    assert html.count('aria-label="Teal"') == 4


def test_every_channel_and_category_dropdown_carries_badges(client: TestClient) -> None:
    client.post("/channels", data={"name": "BPI Payroll", "color": "#a83f28"})
    channel_id = str(_channels()[0].id)
    client.post("/expense-categories", data={"name": "Food", "color": "#7c8a63"})
    template = payout_id()
    client.post(
        "/expenses",
        data={
            "name": "Rent",
            "amount": "1",
            "channel_id": channel_id,
            "payout_template_id": template,
        },
    )
    client.post(
        "/one-time-expenses",
        data={
            "name": "TV",
            "amount": "1",
            "channel_id": channel_id,
            "payout_template_id": template,
            "date": "2026-01-01",
        },
    )
    client.post("/goals", data={"name": "g", "target": "1", "months": "1"})
    client.post("/assets", data={"name": "a", "amount": "1"})
    client.post("/credit", data={"name": "c", "limit": "1", "used": "0"})

    found = 0
    for url in ("/expenses", "/goals", "/assets", "/credit", "/cashflow"):
        html = client.get(url).text
        for select_html in re.findall(r"<select\b.*?</select>", html, re.S):
            for option in re.findall(r"<option\b.*?>\s*[^<]*", select_html, re.S):
                label = option.rsplit(">", 1)[1].strip()
                if label == "BPI Payroll":
                    assert 'data-badge="BP"' in option, (url, option)
                    assert 'data-badge-color="#a83f28"' in option, (url, option)
                    found += 1
                elif label == "Food":
                    assert 'data-badge="F"' in option, (url, option)
                    found += 1
    assert found >= 12
