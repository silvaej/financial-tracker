"""Money in channels on Assets and Overview (#331), and Overview's layout (#332)."""

import re

import pytest
from fastapi.testclient import TestClient

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id

FRAGMENT = {"HX-Request": "true"}


pytestmark = pytest.mark.usefixtures("start_of_september")


def _channel(client: TestClient, name: str, amount: str, kind: str = "") -> None:
    data = {"name": name, "color": "#123456", "current_amount": amount, "channel_type": kind}
    client.post("/channels", data=data)


def _totals() -> dict[str, float]:
    with TestingSessionLocal() as db:
        return crud.asset_totals(db, TEST_USER_ID)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_totals_count_channel_money_but_not_credit_cards(client: TestClient) -> None:
    _channel(client, "Bank", "1,000")
    _channel(client, "Card", "700", "Credit Card")
    client.post("/assets", data={"name": "Stocks", "amount": "500"})

    assert _totals() == {"total": 1500, "in_channels": 1000, "other": 500}
    page = client.get("/assets", headers=FRAGMENT).text
    holdings = page.split('data-list="holdings"')[1].split('data-list="assets"')[0]
    assert "Bank" in holdings and "Card" not in holdings
    assert "Credit cards are debt" not in page
    assert "Total assets ₱1,500.00" in _text(client.get("/", headers=FRAGMENT).text)


def test_channel_balance_is_edited_from_assets(client: TestClient) -> None:
    _channel(client, "Bank", "0")

    page = client.patch("/assets/channels/1", data={"current_amount": "2,500.50"}).text

    assert "₱2,500.50" in page
    assert _totals()["in_channels"] == 2500.5


def test_another_users_balance_is_not_editable(client: TestClient) -> None:
    with TestingSessionLocal() as db:
        other = crud.create_user(db, "other@example.com")
        db.add(models.Channel(name="Theirs", color="#123456", user_id=other.id))
        db.commit()

    response = client.patch("/assets/channels/1", data={"current_amount": "5"})

    assert response.status_code == 404


def test_overview_warns_once_per_account_with_its_payout_days(client: TestClient) -> None:
    _channel(client, "Bank", "0")
    with TestingSessionLocal() as db:
        me = db.get(models.User, TEST_USER_ID)
        assert me is not None
        me.payouts_per_month = 2
        db.commit()
        for day in (10, 25):
            data = schemas.PayoutTemplateCreate(payout_day=day, receiving_channel_id=1)
            crud.create_payout_template(db, data, TEST_USER_ID)
    for name, template in (("Rent", "1"), ("Phone", "2")):
        client.post(
            "/expenses",
            data={
                "name": name,
                "amount": "500",
                "channel_id": "1",
                "payout_template_id": template,
            },
        )

    client.get("/cashflow")  # opens the month's boards
    page = _text(client.get("/", headers=FRAGMENT).text)

    assert page.count("Bank goes negative 10th 25th") == 1


def test_every_donut_slice_is_focusable_and_named(client: TestClient) -> None:
    _channel(client, "Bank", "0")
    client.post(
        "/expenses",
        data={
            "name": "Rent",
            "amount": "500",
            "channel_id": "1",
            "payout_template_id": payout_id(),
        },
    )

    page = client.get("/", headers=FRAGMENT).text

    slices = re.findall(
        r'<g class="slice"\s+tabindex="0"\s+role="img"\s+aria-label="([^"]*)"', page
    )
    assert slices == ["Uncategorized, ₱500.00, 100%"]
    assert 'class="legend' not in page
