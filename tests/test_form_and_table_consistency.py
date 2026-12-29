"""Phone forms, table consistency and small wording fixes (#333-#336)."""

import re

import pytest
from fastapi.testclient import TestClient

from app import crud, models
from app.config import settings
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id, today

FRAGMENT = {"HX-Request": "true"}


def _channel(client: TestClient, name: str) -> None:
    client.post("/channels", data={"name": name, "color": "#123456"})


def _selected(page: str, form: str) -> str:
    """The pre-selected channel of an add form's dropdown."""
    select = re.search(
        rf'form="{form}"[^>]*aria-label="[^"]*[Cc]hannel">(.*?)</select>', page, re.S
    )
    assert select is not None
    chosen = re.search(r"selected>([^<]*)</option>", select[1])
    return chosen[1] if chosen else ""


def test_delete_user_dialog_asks_for_the_masked_email(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestingSessionLocal() as db:
        me = db.get(models.User, TEST_USER_ID)
        assert me is not None
        monkeypatch.setattr(settings, "admin_emails", me.email)
        other = crud.create_user(db, "someone@example.com")
        other.display_name = "Some One"
        db.commit()

    page = client.get("/admin", headers=FRAGMENT).text

    emails = re.findall(r'data-user-email="([^"]*)"', page)
    assert crud.mask_email("someone@example.com") in emails
    assert "Some One" not in emails


@pytest.mark.parametrize(
    ("path", "form"),
    [
        ("/assets", "add-asset-form"),
        ("/goals", "add-goal-form"),
        ("/credit", "add-credit-form"),
        ("/expenses", "add-payout-template-form"),
    ],
)
def test_add_forms_open_on_the_first_channel(client: TestClient, path: str, form: str) -> None:
    _channel(client, "Zed")
    _channel(client, "Abe")

    assert _selected(client.get(path, headers=FRAGMENT).text, form) == "Abe"


def test_bill_sheet_saves_paid_with_the_rest_of_the_form(client: TestClient) -> None:
    _channel(client, "Bank")
    payout = payout_id()
    bill = {"name": "Rent", "amount": "100", "channel_id": "1", "payout_template_id": payout}
    client.post("/expenses", data=bill)

    def paid() -> bool:
        with TestingSessionLocal() as db:
            expense = db.get(models.Expense, 1)
            assert expense is not None
            return crud.expense_is_paid(expense, today())

    client.patch("/expenses/1", data={**bill, "paid": ["false", "true"]})
    assert paid()
    client.patch("/expenses/1", data={**bill, "paid": "false"})
    assert not paid()


def test_sheets_offer_a_button_per_payout(client: TestClient) -> None:
    _channel(client, "Bank")
    payout_id()

    page = client.get("/expenses", headers=FRAGMENT).text

    # The bill and one-time add rows.
    assert page.count('class="payout-buttons sheet-only"') == 2


def test_payout_columns_and_currency_label(client: TestClient) -> None:
    page = client.get("/expenses", headers=FRAGMENT).text
    heads = [page.index(text) for text in (">Payout day<", ">Receiving channel<", ">Income<")]

    assert heads == sorted(heads)
    assert ("PHP", "₱ PHP — Philippine Peso") in crud.CURRENCY_OPTIONS
