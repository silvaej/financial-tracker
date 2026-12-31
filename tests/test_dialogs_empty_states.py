"""Consistent dialogs, wording and empty states (#273)."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import crud, schemas
from app.config import settings
from tests.conftest import TestingSessionLocal

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def _template_sources() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(TEMPLATES.rglob("*.html")))


def _create_channel(client: TestClient, name: str = "BPI") -> str:
    response = client.post("/channels", data={"name": name, "color": "#000000"})
    match = re.search(r'hx-patch="/channels/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def _create_payout(client: TestClient, channel_id: str = "") -> str:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r'hx-patch="/payout-templates/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_every_confirm_question_opens_with_the_verb_on_its_button() -> None:
    questions = re.findall(r'hx-confirm="([^"]*)"', _template_sources())
    assert questions
    # Vista's two extra verbs name their button with data-confirm-ok.
    assert {q.split(" ")[0] for q in questions} == {"Delete", "Remove", "Revoke", "Leave", "Make"}


def test_confirm_button_takes_its_verb_from_the_question(client: TestClient) -> None:
    page = client.get("/").text
    assert 'const verb = evt.detail.question.split(" ")[0];' in page
    assert 'trigger.confirmOk || (["Remove", "Revoke"].includes(verb) ? verb : "Delete")' in page
    assert 'confirmOkBtn.textContent = "Delete";' not in page


def test_interface_says_recurring_payout(client: TestClient) -> None:
    assert "payout template" not in client.get("/expenses").text.lower()
    assert "No recurring payouts yet" in client.get("/expenses").text

    _create_payout(client, _create_channel(client))
    page = client.get("/expenses").text
    assert 'hx-confirm="Delete this recurring payout?"' in page
    assert "payout template" not in page.lower()


def test_crud_error_messages_say_recurring_payout(client: TestClient) -> None:
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    channel_id = _create_channel(client)
    payout_template_id = _create_payout(client, channel_id)

    duplicate = client.post(
        "/payout-templates",
        data={"income_amount": "1", "receiving_channel_id": "", "payout_day": "15"},
    )
    channel_in_use = client.delete(f"/channels/{channel_id}")
    client.post(
        "/expenses",
        data={
            "name": "Rent",
            "amount": "1",
            "channel_id": channel_id,
            "payout_template_id": payout_template_id,
        },
    )
    payout_in_use = client.delete(f"/payout-templates/{payout_template_id}")

    for response in (duplicate, channel_in_use, payout_in_use):
        assert response.status_code == 409
        detail = response.json()["detail"].lower()
        assert "recurring payout" in detail
        assert "payout template" not in detail


def test_admin_orphan_table_says_recurring_payouts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")
    with TestingSessionLocal() as db:
        crud.create_payout_template(db, schemas.PayoutTemplateCreate(payout_day=15), None)

    page = client.get("/admin").text
    assert '<td data-label="Table">recurring payouts</td>' in page
    assert '<td data-label="Table">payout_templates</td>' not in page


@pytest.mark.parametrize(
    ("url", "labels"),
    [
        (
            "/expenses",
            [
                "channels",
                "recurring payouts",
                "categories",
                "recurring expenses",
                "one-time expenses",
            ],
        ),
        ("/goals", ["goals"]),
        ("/credit", ["credit lines"]),
        ("/assets", ["assets"]),
        ("/", ["goals", "credit lines"]),
    ],
)
def test_empty_lists_have_no_dashes(client: TestClient, url: str, labels: list[str]) -> None:
    with TestingSessionLocal() as db:
        for category in crud.list_expense_categories(db, 1):
            db.delete(category)
        db.commit()

    page = client.get(url).text
    assert "---" not in page.split("<script")[0]
    for label in labels:
        assert re.search(rf">\s*No {label} yet\s*<", page), label


@pytest.mark.parametrize(
    ("url", "data", "view"),
    [
        ("/goals", {"name": "Trip", "target": "100", "months": "1"}, "goal"),
        ("/credit", {"name": "Card", "limit": "100"}, "credit"),
        ("/assets", {"name": "Fund", "amount": "100"}, "asset"),
        (
            "/payout-templates",
            {"payout_day": "15", "income_amount": "1", "receiving_channel_id": ""},
            "payout-template",
        ),
    ],
)
def test_row_with_no_channel_shows_a_blank_value(
    client: TestClient, url: str, data: dict[str, str], view: str
) -> None:
    page = client.post(url, data=data).text
    cells = re.findall(rf'<span class="view-{view}-\d+">(.*?)</span>', page, re.S)
    assert cells
    assert any(cell.strip() == "" for cell in cells)
    assert "—" not in "".join(cells)


def test_goals_table_drops_the_cash_flow_funding_note(client: TestClient) -> None:
    page = client.post("/goals", data={"name": "Trip", "target": "100", "months": "1"}).text
    assert "Trip" in page
    assert "Also funded via Cash Flow" not in page


def test_phone_empty_and_filtered_out_lists(client: TestClient) -> None:
    page = client.get("/expenses", headers={"HX-Request": "true"}).text

    assert 'class="list-empty"' in page
    assert '<span class="md:hidden">bills</span>' in page
    assert 'match these filters<span class="max-md:hidden">.</span>' in page
