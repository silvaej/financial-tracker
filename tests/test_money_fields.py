"""Money fields submit with thousands commas (#284)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from tests.conftest import TestingSessionLocal


def _stored_assets() -> list[float]:
    with TestingSessionLocal() as db:
        return [float(v) for v in db.scalars(select(models.Asset.amount))]


@pytest.mark.parametrize(
    "typed,stored",
    [("1,234,567.5", 1_234_567.5), ("1,000", 1000.0), ("99,999,999.99", 99_999_999.99)],
)
def test_commas_are_stripped(client: TestClient, typed: str, stored: float) -> None:
    response = client.post("/assets", data={"name": "x", "amount": typed})

    assert response.status_code == 200
    assert _stored_assets() == [stored]


NOT_AMOUNTS = [
    "12,50",
    "1.234,56",
    "1.234.567",
    "1 234,50",
    "0,5",
    "0,500",
    "1,5",
    "1,23,456",
    "1,000e3000",
    "1e5",
    "1_000",
    "(500)",
    "12.999",
    "1,234.5.6",
    "nan",
    "inf",
    ".",
    "-",
]


@pytest.mark.parametrize("typed", [*NOT_AMOUNTS, "100,000,000", "-500"])
def test_bad_amounts_are_still_rejected(client: TestClient, typed: str) -> None:
    response = client.post("/assets", data={"name": "x", "amount": typed})

    assert response.status_code == 422
    assert _stored_assets() == []


def test_optional_money_fields_take_commas_or_nothing(client: TestClient) -> None:
    goal = {"name": "g", "target": "2,000", "months": "1"}
    assert client.post("/goals", data={**goal, "allocated": "1,500"}).status_code == 200
    assert client.post("/goals", data={**goal, "allocated": ""}).status_code == 200

    with TestingSessionLocal() as db:
        rows = db.scalars(select(models.Goal).order_by(models.Goal.id)).all()
        assert [(float(g.target), float(g.allocated)) for g in rows] == [(2000, 1500), (2000, 0)]


def test_a_saved_amount_is_edited_as_a_text_field_with_commas(client: TestClient) -> None:
    html = client.post("/assets", data={"name": "x", "amount": "1,234,567.5"}).text

    assert 'value="1,234,567.50"' in html
    assert 'class="money-symbol" aria-hidden="true">₱</span>' in html
    assert 'inputmode="decimal"' in html
    # The range filter keeps comparing plain numbers.
    assert 'data-f-amount="1234567.5' in html


@pytest.mark.parametrize(
    "url,data,field",
    [
        ("/assets", {"name": "x"}, "amount"),
        ("/credit", {"name": "x"}, "limit"),
        ("/credit", {"name": "x", "limit": "1"}, "used"),
        ("/goals", {"name": "x"}, "target"),
        ("/goals", {"name": "x", "target": "1"}, "allocated"),
        ("/payout-templates", {"payout_day": "3"}, "income_amount"),
        ("/expenses", {"name": "x", "channel_id": "1", "payout_template_id": "1"}, "amount"),
        (
            "/one-time-expenses",
            {"name": "x", "channel_id": "1", "payout_template_id": "1", "date": "2026-01-01"},
            "amount",
        ),
        ("/transfers", {"payout_id": "1", "from_channel_id": "1"}, "amount"),
        ("/goal-contributions", {"goal_id": "1", "channel_id": "1", "payout_id": "1"}, "amount"),
    ],
)
def test_every_money_route_refuses_bad_text_with_a_readable_message(
    client: TestClient, url: str, data: dict[str, str], field: str
) -> None:
    for typed in NOT_AMOUNTS:
        response = client.post(url, data={**data, field: typed})

        assert response.status_code == 422, typed
        assert response.json() == {"detail": f"{field}: Enter an amount like 1,234.50"}, typed


def test_a_channel_balance_takes_a_negative_amount_but_not_bad_text(client: TestClient) -> None:
    client.post("/channels", data={"name": "A"})
    with TestingSessionLocal() as db:
        channel = db.scalars(select(models.Channel.id)).one()
    form = {"name": "A", "color": "#000000"}

    bad = client.patch(f"/channels/{channel}", data={**form, "current_amount": "0,500"})
    good = client.patch(f"/channels/{channel}", data={**form, "current_amount": "-1,500.25"})

    assert (bad.status_code, good.status_code) == (422, 200)
    with TestingSessionLocal() as db:
        assert float(db.scalars(select(models.Channel.current_amount)).one()) == -1500.25
