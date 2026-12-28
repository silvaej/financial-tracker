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


@pytest.mark.parametrize("typed", ["100,000,000", "1,5", "1,23,456", "nan", "inf", "1,000e3000"])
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
