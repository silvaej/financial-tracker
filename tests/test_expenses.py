import re
from collections.abc import Callable
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id, today


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_create_and_delete_expense(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "150.75",
            "channel_id": channel_id,
        },
    )
    assert create.status_code == 200
    assert "Groceries" in create.text
    assert "150.75" in create.text

    match = re.search(r"/expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    response = client.delete(f"/expenses/{expense_id}")
    assert response.status_code == 200
    assert "Groceries" not in response.text


def test_create_expense_with_due_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "12000",
            "channel_id": channel_id,
            "due_day": "5",
        },
    )
    assert create.status_code == 200
    assert "Rent" in create.text
    # The Due column should render the day-of-month next to the expense.
    assert re.search(r'data-label="Due">\s*<span[^>]*>\s*5\s*<', create.text) is not None


def test_create_expense_without_due_day_leaves_it_blank(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "150.75",
            "channel_id": channel_id,
        },
    )
    assert create.status_code == 200
    assert "Groceries" in create.text


def test_create_expense_rejects_zero_or_negative_amount(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    for amount in ("0", "-50"):
        response = client.post(
            "/expenses",
            data={
                "payout_template_id": payout_id(),
                "name": "Groceries",
                "amount": amount,
                "channel_id": channel_id,
            },
        )
        assert response.status_code == 422


def test_validation_error_detail_is_a_plain_string_not_a_list(client: TestClient) -> None:
    # base.html's global htmx:responseError listener does
    # `alertMessage.textContent = data.detail` for every error path in this
    # app -- if `detail` were pydantic's default list-of-dicts shape instead
    # of a plain string, the user-facing alert would render "[object Object]".
    channel_id = _create_channel(client, "BPI")

    response = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "-50",
            "channel_id": channel_id,
        },
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, str)
    assert "amount" in detail


def test_create_expense_rejects_whitespace_only_name(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    response = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "   ",
            "amount": "150.75",
            "channel_id": channel_id,
        },
    )
    assert response.status_code == 422


def test_update_expense(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    other_channel_id = _create_channel(client, "GCash")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "150.75",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    updated = client.patch(
        f"/expenses/{expense_id}",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries (updated)",
            "amount": "200",
            "channel_id": other_channel_id,
            "due_day": "10",
        },
    )
    assert updated.status_code == 200
    assert "Groceries (updated)" in updated.text
    assert "200.00" in updated.text
    assert re.search(r'data-label="Due">\s*<span[^>]*>\s*10\s*<', updated.text) is not None


def test_update_expense_is_isolated_per_user() -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_expense = crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id(other_user_id)),
                name="Someone else's rent",
                amount=5000,
                channel_id=other_channel.id,
            ),
            other_user_id,
        )

        my_channel = crud.create_channel(db, schemas.ChannelCreate(name="Mine"), TEST_USER_ID)

        result = crud.update_expense(
            db,
            other_expense.id,
            schemas.ExpenseUpdate(
                payout_template_id=int(payout_id()),
                name="Hijacked",
                amount=1,
                channel_id=my_channel.id,
            ),
            TEST_USER_ID,
        )
        assert result is None

        untouched = db.get(models.Expense, other_expense.id)
        assert untouched is not None
        assert untouched.name == "Someone else's rent"
        assert float(untouched.amount) == 5000.0
    finally:
        db.close()


def test_update_expense_requires_owned_fks(client: TestClient) -> None:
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
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "150.75",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    response = client.patch(
        f"/expenses/{expense_id}",
        data={
            "payout_template_id": payout_id(),
            "name": "Groceries",
            "amount": "150.75",
            "channel_id": other_channel_id,
        },
    )
    assert response.status_code == 404


def test_mark_expense_paid_and_unpaid(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "12000",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)

    # A brand-new expense starts unpaid.
    assert re.search(rf'expenses/{expense_id}/paid"[^>]*(?<!checked)>', create.text) is not None

    paid = client.patch(f"/expenses/{expense_id}/paid", data={"paid": "on"})
    assert paid.status_code == 200
    assert re.search(rf'expenses/{expense_id}/paid"[^>]*checked>', paid.text) is not None

    # Unchecking a checkbox omits it from the submitted form entirely --
    # mirrors real browser behavior (see the round_up_to_hundred checkbox
    # pattern elsewhere in this app).
    unpaid = client.patch(f"/expenses/{expense_id}/paid", data={})
    assert unpaid.status_code == 200
    assert re.search(rf'expenses/{expense_id}/paid"[^>]*checked>', unpaid.text) is None


def test_expense_paid_resets_at_month_boundary() -> None:
    """Regression test for #236: marking an expense paid doesn't persist past
    a real calendar month boundary -- crud.expense_is_paid reads paid/unpaid
    against whatever `today` is passed in, so the marker simply stops
    applying once the month rolls over, with no reset action to perform."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        expense = crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Rent",
                amount=12000,
                channel_id=channel.id,
            ),
            TEST_USER_ID,
        )

        crud.set_expense_paid(db, expense.id, TEST_USER_ID, True)
        db.refresh(expense)

        assert crud.expense_is_paid(expense, today()) is True
        # A different real calendar month reads it as unpaid again -- the
        # marker doesn't carry over, and nothing had to be unchecked.
        assert crud.expense_is_paid(expense, date(2099, 1, 1)) is False

        crud.set_expense_paid(db, expense.id, TEST_USER_ID, False)
        db.refresh(expense)
        assert crud.expense_is_paid(expense, today()) is False
    finally:
        db.close()


def test_mark_expense_paid_requires_ownership(client: TestClient) -> None:
    response = client.patch("/expenses/999999/paid", data={"paid": "on"})
    assert response.status_code == 404


def test_pause_and_resume_expense(client: TestClient) -> None:
    """Regression test for #86: pausing an expense keeps the row (name still
    shown, "Paused" pill appears) instead of deleting it."""
    channel_id = _create_channel(client, "BPI")

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Netflix",
            "amount": "549",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)", create.text)
    assert match is not None
    expense_id = match.group(1)
    assert ">· Paused</span>" not in create.text

    paused = client.patch(f"/expenses/{expense_id}/active", data={"active": "false"})
    assert paused.status_code == 200
    assert "Netflix" in paused.text
    assert ">· Paused</span>" in paused.text

    resumed = client.patch(f"/expenses/{expense_id}/active", data={"active": "true"})
    assert resumed.status_code == 200
    assert "Netflix" in resumed.text
    assert ">· Paused</span>" not in resumed.text


def test_pause_expense_requires_ownership(client: TestClient) -> None:
    response = client.patch("/expenses/999999/active", data={"active": "false"})
    assert response.status_code == 404


def test_paused_expense_excluded_from_channel_balance() -> None:
    """A paused expense keeps its row (channel/amount/history intact) but no
    longer counts toward its board's balance calculation."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(
                payout_day=15, income_amount=1000, receiving_channel_id=channel.id
            ),
            TEST_USER_ID,
        )
        board = db.scalar(select(models.Payout))
        assert board is not None

        expense = crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Netflix",
                amount=549,
                channel_id=channel.id,
            ),
            TEST_USER_ID,
        )

        balances = {c.id: net for c, net in crud.channel_balances(db, board.id, TEST_USER_ID)}
        assert balances[channel.id] == 1000 - 549

        crud.set_expense_active(db, expense.id, TEST_USER_ID, False)
        balances = {c.id: net for c, net in crud.channel_balances(db, board.id, TEST_USER_ID)}
        assert balances[channel.id] == 1000

        crud.set_expense_active(db, expense.id, TEST_USER_ID, True)
        balances = {c.id: net for c, net in crud.channel_balances(db, board.id, TEST_USER_ID)}
        assert balances[channel.id] == 1000 - 549
    finally:
        db.close()


def _template_on(day: int) -> str:
    with TestingSessionLocal() as db:
        data = schemas.PayoutTemplateCreate(payout_day=day)
        return str(crud.create_payout_template(db, data, TEST_USER_ID).id)


def _counts_from(expense_id: str) -> date | None:
    with TestingSessionLocal() as db:
        expense = db.get(models.Expense, int(expense_id))
        assert expense is not None
        return expense.counts_from


def test_a_new_bill_does_not_come_out_of_a_payout_already_past(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "Maya Black")
    freeze_today(date(2026, 12, 20))
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    thirtieth = _template_on(30)
    fifteenth = _template_on(15)

    freeze_today(date(2027, 1, 1))
    response = client.post(
        "/expenses",
        data={
            "payout_template_id": thirtieth,
            "name": "Insurance",
            "amount": "10000",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)", response.text)
    assert match is not None
    expense_id = match.group(1)
    assert _counts_from(expense_id) == date(2027, 1, 30)
    assert "10,000.00" not in client.get("/cashflow?year=2026&month=12").text

    # Still ahead, so moving the bill takes the new payout's next pay day.
    client.patch(
        f"/expenses/{expense_id}",
        data={
            "payout_template_id": fifteenth,
            "name": "Insurance",
            "amount": "10000",
            "channel_id": channel_id,
        },
    )
    assert _counts_from(expense_id) == date(2027, 1, 15)
