import re
from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id


def _png_bytes() -> bytes:
    # Valid 1x1 transparent PNG.
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360606060000000050001a5f6454000000000"
        "49454e44ae426082"
    )


def _pdf_bytes() -> bytes:
    # Not a fully-structured PDF -- read_receipt_upload only checks the
    # standard "%PDF-" magic-byte header, so this is enough to exercise it.
    return b"%PDF-1.4\n%%EOF"


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(rf'value="{re.escape(name)}">.*?/channels/(\d+)"', response.text, re.DOTALL)
    assert match is not None
    return match.group(1)


def _create_payout_template(client: TestClient, payout_day: int, channel_id: str) -> str:
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": "1000",
            "receiving_channel_id": channel_id,
            "payout_day": str(payout_day),
        },
    )
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


@pytest.mark.usefixtures("september_2026")
def test_create_and_delete_one_time_expense(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    assert create.status_code == 200
    assert "Aircon Repair" in create.text
    assert "3,500.00" in create.text
    assert "09/10/2026" in create.text

    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    response = client.delete(f"/one-time-expenses/{expense_id}")
    assert response.status_code == 200
    assert "Aircon Repair" not in response.text


def test_create_one_time_expense_rejects_zero_or_negative_amount(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    for amount in ("0", "-50"):
        response = client.post(
            "/one-time-expenses",
            data={
                "payout_template_id": payout_id(),
                "name": "Gift",
                "amount": amount,
                "channel_id": channel_id,
                "date": "2026-09-10",
            },
        )
        assert response.status_code == 422


def test_create_one_time_expense_rejects_whitespace_only_name(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    response = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "   ",
            "amount": "500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    assert response.status_code == 422


@pytest.mark.usefixtures("september_2026")
def test_update_one_time_expense(client: TestClient) -> None:
    """#240 phase 5b: a one-time expense's month is derived purely from its
    own `date` now -- there's no more payout/cycle selection to switch on
    update, so this only exercises switching name/amount/channel/date."""
    channel_id = _create_channel(client, "BPI")
    other_channel_id = _create_channel(client, "GCash")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    updated = client.patch(
        f"/one-time-expenses/{expense_id}",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit (updated)",
            "amount": "2000",
            "channel_id": other_channel_id,
            "date": "2026-09-22",
        },
    )
    assert updated.status_code == 200
    assert "Vet Visit (updated)" in updated.text
    assert "2,000.00" in updated.text
    assert "09/22/2026" in updated.text


def test_update_one_time_expense_requires_owned_fks(client: TestClient) -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_channel_id = str(other_channel.id)
    finally:
        db.close()

    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    response = client.patch(
        f"/one-time-expenses/{expense_id}",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": other_channel_id,
            "date": "2026-09-10",
        },
    )
    assert response.status_code == 404


def test_one_time_expense_edit_is_isolated_per_user() -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_expense = crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                payout_template_id=int(payout_id(other_user_id)),
                name="Someone else's spend",
                amount=500,
                channel_id=other_channel.id,
                date=date(2026, 9, 10),
            ),
            other_user_id,
        )

        my_channel = crud.create_channel(db, schemas.ChannelCreate(name="Mine"), TEST_USER_ID)

        result = crud.update_one_time_expense(
            db,
            other_expense.id,
            schemas.OneTimeExpenseUpdate(
                payout_template_id=int(payout_id()),
                name="Hijacked",
                amount=1,
                channel_id=my_channel.id,
                date=date(2026, 9, 10),
            ),
            TEST_USER_ID,
        )
        assert result is None

        untouched = db.get(models.OneTimeExpense, other_expense.id)
        assert untouched is not None
        assert untouched.name == "Someone else's spend"
        assert float(untouched.amount) == 500.0
    finally:
        db.close()


def test_delete_one_time_expense_requires_ownership() -> None:
    """delete_one_time_expense is a silent no-op for a row that doesn't
    belong to the acting user -- matches delete_expense/_delete_owned's
    established behavior elsewhere in this app."""
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_expense = crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                payout_template_id=int(payout_id(other_user_id)),
                name="Someone else's spend",
                amount=500,
                channel_id=other_channel.id,
                date=date(2026, 9, 10),
            ),
            other_user_id,
        )

        crud.delete_one_time_expense(db, other_expense.id, TEST_USER_ID)

        untouched = db.get(models.OneTimeExpense, other_expense.id)
        assert untouched is not None
    finally:
        db.close()


@pytest.mark.usefixtures("september_2026")
def test_one_time_expense_subtracted_from_channel_balance() -> None:
    """Ties into the same balance math as a recurring Expense row -- see
    crud._all_channel_balances."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        cycle = crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(
                payout_day=15, income_amount=1000, receiving_channel_id=channel.id
            ),
            TEST_USER_ID,
        )
        crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Aircon Repair",
                amount=350,
                channel_id=channel.id,
                date=date(2026, 9, 10),
            ),
            TEST_USER_ID,
        )

        # This test's only PayoutTemplate and only CashFlowMonth are both the
        # first (and only) row of their kind in this fresh per-test DB, so
        # cycle.id also happens to be the right board_id here --
        # channel_balances() itself has taken a board_id, not a
        # payout_template_id, since #240 phase 5a.
        balances = {c.id: net for c, net in crud.channel_balances(db, cycle.id, TEST_USER_ID)}
        # Dated before the first board, so it comes out of that one: 1000 - 350.
        assert balances[channel.id] == 650
    finally:
        db.close()


def test_delete_channel_in_use_by_one_time_expense_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


def test_delete_payout_template_in_use_by_one_time_expense_is_rejected(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "BPI")
    cycle_id = _create_payout_template(client, 15, channel_id)
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": cycle_id,
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )

    response = client.delete(f"/payout-templates/{cycle_id}")
    assert response.status_code == 409


def test_delete_category_in_use_by_one_time_expense_is_rejected(client: TestClient) -> None:
    category_response = client.post(
        "/expense-categories", data={"name": "Repairs", "color": "#8a8a8a"}
    )
    match = re.search(
        r'value="Repairs">.*?/expense-categories/(\d+)"', category_response.text, re.DOTALL
    )
    assert match is not None
    category_id = match.group(1)

    channel_id = _create_channel(client, "BPI")
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "category_id": category_id,
            "date": "2026-09-10",
        },
    )

    response = client.delete(f"/expense-categories/{category_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


@pytest.mark.usefixtures("september_2026")
def test_upload_receipt_on_create_is_served_back(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("receipt.png", _png_bytes(), "image/png")},
    )
    assert create.status_code == 200
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    assert f'/one-time-expenses/{expense_id}/receipt"' in create.text

    receipt = client.get(f"/one-time-expenses/{expense_id}/receipt")
    assert receipt.status_code == 200
    assert receipt.headers["content-type"] == "image/png"
    assert receipt.headers["x-content-type-options"] == "nosniff"
    assert receipt.content == _png_bytes()


def test_upload_pdf_receipt_is_accepted(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("receipt.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert create.status_code == 200
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    receipt = client.get(f"/one-time-expenses/{expense_id}/receipt")
    assert receipt.status_code == 200
    assert receipt.headers["content-type"] == "application/pdf"
    assert receipt.content == _pdf_bytes()


def test_create_one_time_expense_without_receipt_has_no_paperclip(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    assert create.status_code == 200
    assert "/receipt" not in create.text


def test_upload_receipt_rejects_non_image_non_pdf_file(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    response = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("evil.txt", b"not a receipt", "text/plain")},
    )
    assert response.status_code == 400
    assert "PDF" in response.json()["detail"]


def test_upload_oversized_receipt_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    oversized = b"%PDF-1.4\n" + b"\xff" * (5 * 1024 * 1024 + 1)
    response = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("receipt.pdf", oversized, "application/pdf")},
    )
    assert response.status_code == 400
    assert "under" in response.json()["detail"]


def test_remove_receipt(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("receipt.png", _png_bytes(), "image/png")},
    )
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    removed = client.delete(f"/one-time-expenses/{expense_id}/receipt")
    assert removed.status_code == 200
    assert f'/one-time-expenses/{expense_id}/receipt"' not in removed.text

    missing = client.get(f"/one-time-expenses/{expense_id}/receipt")
    assert missing.status_code == 404


@pytest.mark.usefixtures("september_2026")
def test_upload_receipt_on_update(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )
    match = re.search(r"/one-time-expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    updated = client.patch(
        f"/one-time-expenses/{expense_id}",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "3500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
        files={"receipt": ("receipt.png", _png_bytes(), "image/png")},
    )
    assert updated.status_code == 200
    assert f'/one-time-expenses/{expense_id}/receipt"' in updated.text


def test_get_receipt_requires_ownership(client: TestClient) -> None:
    """The `client` fixture is authenticated as TEST_USER_ID, so fetching a
    receipt that belongs to a different user must 404 the same way any
    other cross-user lookup in this app does."""
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_expense = crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                payout_template_id=int(payout_id(other_user_id)),
                name="Someone else's spend",
                amount=500,
                channel_id=other_channel.id,
                date=date(2026, 9, 10),
            ),
            other_user_id,
        )
        crud.set_one_time_expense_receipt(db, other_expense.id, b"data", "image/png", other_user_id)
        other_expense_id = other_expense.id
    finally:
        db.close()

    response = client.get(f"/one-time-expenses/{other_expense_id}/receipt")
    assert response.status_code == 404


@pytest.mark.usefixtures("september_2026")
def test_saved_date_is_marked_up_for_the_browser_and_has_no_month_column(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "GCash")
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Dental cleaning",
            "amount": "1800",
            "channel_id": channel_id,
            "date": "2026-09-05",
        },
    )

    page = client.get("/expenses").text.split('id="page-skeleton-overlay"')[0]

    # The row and the phone card's second line.
    assert page.count('<time class="js-date" datetime="2026-09-05">09/05/2026</time>') == 2
    assert 'data-label="Month"' not in page
    assert "<th>Month</th>" not in page
    # The month filter still has its values to work from.
    assert 'data-f-month="2026-09"' in page
    assert 'data-filter-value="2026-09"' in page


def _add(client: TestClient, channel_id: str, name: str, on: date, amount: str = "100") -> str:
    response = client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": name,
            "amount": amount,
            "channel_id": channel_id,
            "date": on.isoformat(),
        },
    )
    assert response.status_code == 200
    return response.text


def _one_time_section(html: str) -> str:
    start = html.index('data-list="one-time"')
    return html[start : html.index("data-sheet-backdrop", start)]


def test_one_time_list_starts_empty_each_month_but_keeps_the_rows(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2026, 12, 31))
    _add(client, channel_id, "New Year Ham", date(2026, 12, 31))
    _add(client, channel_id, "January Ticket", date(2027, 1, 1))

    section = _one_time_section(client.get("/expenses").text)
    assert "New Year Ham" in section
    assert "January Ticket" in section  # future-dated entries stay listed
    assert "2 total" in section

    freeze_today(date(2027, 1, 1))
    section = _one_time_section(client.get("/expenses").text)
    assert "New Year Ham" not in section
    assert "December 2026" not in section  # nor as a month filter
    assert "January Ticket" in section
    assert "1 total" in section

    freeze_today(date(2027, 2, 1))
    section = _one_time_section(client.get("/expenses").text)
    assert "No one-time expenses yet" in section
    export = client.get("/export/one-time-expenses.csv").text
    assert "New Year Ham" in export
    assert "January Ticket" in export
    with TestingSessionLocal() as db:
        assert len(crud.list_one_time_expenses(db, TEST_USER_ID)) == 2


def test_overview_breakdown_counts_only_this_months_one_time_expenses(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2027, 1, 15))
    _add(client, channel_id, "Last year", date(2026, 12, 31), "1")
    _add(client, channel_id, "Same month last year", date(2026, 1, 15), "2")
    _add(client, channel_id, "This month", date(2027, 1, 1), "4")
    _add(client, channel_id, "Next month", date(2027, 2, 1), "8")

    with TestingSessionLocal() as db:
        breakdown = crud.expense_category_breakdown(db, TEST_USER_ID)
    assert breakdown is not None
    assert breakdown["total"] == 4


def test_saving_a_past_dated_entry_says_it_is_not_listed(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2027, 1, 15))

    assert "not listed here" not in _add(client, channel_id, "Today", date(2027, 1, 15))
    page = _add(client, channel_id, "Old Receipt", date(2026, 12, 31))

    assert "Saved, but not listed here" in page
    assert "Old Receipt is dated" in page
    assert "This list starts at January 2027" in page
    assert 'data-f-name="Old Receipt"' not in page
    match = re.search(r'class="nudge-dismiss"\s+hx-delete="(/one-time-expenses/\d+)"', page)
    assert match is not None
    assert client.delete(match.group(1)).status_code == 200
    assert "Old Receipt" not in client.get("/export/one-time-expenses.csv").text


def test_moving_an_entry_to_a_past_month_says_it_is_not_listed(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2027, 1, 15))
    page = _add(client, channel_id, "Groceries", date(2027, 1, 10))
    match = re.search(r'hx-patch="(/one-time-expenses/\d+)"', page)
    assert match is not None

    updated = client.patch(
        match.group(1),
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "100",
            "channel_id": channel_id,
            "date": "2026-12-10",
        },
    )

    assert "Saved, but not listed here" in updated.text
