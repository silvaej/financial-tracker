import re
from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, manage_users, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id, today

BILL_CHIP = re.compile(r"cal-chip-(?:due|overdue)\b")


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#2f56e8"})
    match = re.search(r'/channels/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def _create_expense(
    client: TestClient, name: str, amount: str, channel_id: str, due_day: int
) -> str:
    response = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": name,
            "amount": amount,
            "channel_id": channel_id,
            "due_day": str(due_day),
        },
    )
    match = re.search(r"/expenses/(\d+)", response.text)
    assert match is not None
    return match.group(1)


def _create_payout_template(
    client: TestClient, payout_day: int, income: str, channel_id: str
) -> str:
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": income,
            "receiving_channel_id": channel_id,
            "payout_day": str(payout_day),
        },
    )
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def _set_payout_date(payout_template_id: str, new_date: date) -> None:
    """Directly repoints a freshly-created PayoutTemplate's paired Payout to
    an explicit date -- same determinism trick test_cashflow.py uses, since
    a brand-new template's own auto-assigned date depends on today's real
    date relative to its payout_day (see crud._most_recent_monthly_occurrence)
    and isn't something a test should have to reverse-engineer."""
    db = TestingSessionLocal()
    try:
        payout = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == int(payout_template_id))
        )
        assert payout is not None
        payout.date = new_date
        db.commit()
    finally:
        db.close()


def _day_cell(html: str, iso_date: str) -> str:
    match = re.search(
        rf'data-date="{re.escape(iso_date)}".*?(?=data-date=|class="cal-day-detail")',
        html,
        re.DOTALL,
    )
    assert match is not None, f"no day cell rendered for {iso_date}"
    return match.group(0)


def _shift(year: int, month: int, delta: int) -> tuple[int, int]:
    return crud._shift_month(year, month, delta)


def test_calendar_page_renders(client: TestClient) -> None:
    response = client.get("/calendar")
    assert response.status_code == 200
    assert "Calendar" in response.text
    assert 'id="calendar-page"' in response.text


def test_bill_shows_on_correct_day_of_viewed_month(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_expense(client, "Rent", "12000", channel_id, due_day=5)

    now = today()
    response = client.get("/calendar")
    assert response.status_code == 200
    cell = _day_cell(response.text, date(now.year, now.month, 5).isoformat())
    assert "Rent" in cell
    assert "cal-chip-due" in cell or "cal-chip-overdue" in cell


def test_payout_shows_on_its_real_dated_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 10, "32000", channel_id)
    now = today()
    target_date = date(now.year, now.month, 15)
    _set_payout_date(template_id, target_date)

    response = client.get("/calendar")
    assert response.status_code == 200
    cell = _day_cell(response.text, target_date.isoformat())
    assert "cal-chip-payout" in cell
    assert "payout" in cell


def test_paused_expense_does_not_show(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    expense_id = _create_expense(client, "Netflix", "549", channel_id, due_day=7)
    response = client.patch(f"/expenses/{expense_id}/active", data={"active": "false"})
    assert response.status_code == 200

    now = today()
    response = client.get("/calendar")
    cell = _day_cell(response.text, date(now.year, now.month, 7).isoformat())
    assert "Netflix" not in cell


def test_month_nav_shows_adjacent_month_own_data(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 20, "5000", channel_id)
    now = today()
    next_year, next_month = _shift(now.year, now.month, 1)
    target_date = date(next_year, next_month, 20)
    _set_payout_date(template_id, target_date)

    # The current month's own view's nav dict should point prev/next at
    # exactly the adjacent months -- same shape as Cash Flow's nav.
    current = client.get("/calendar")
    assert current.status_code == 200
    assert f"/calendar?year={next_year}&amp;month={next_month}" in current.text

    # Querying that next month directly (as clicking the arrow would) shows
    # this payout on its real dated day -- the current month's own grid
    # doesn't reach that far forward, so there's nothing to assert absent.
    next_response = client.get(f"/calendar?year={next_year}&month={next_month}")
    assert next_response.status_code == 200
    next_cell = _day_cell(next_response.text, target_date.isoformat())
    assert "cal-chip-payout" in next_cell


def test_selecting_a_day_updates_the_detail_panel(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_expense(client, "Phone", "999", channel_id, due_day=25)

    now = today()
    target_date = date(now.year, now.month, 25)
    response = client.get(
        f"/calendar/day?year={now.year}&month={now.month}&date={target_date.isoformat()}"
    )
    assert response.status_code == 200
    assert 'id="calendar-day-detail"' in response.text
    assert "Phone" in response.text
    assert "999" in response.text

    # A day with nothing due/expected renders the empty state instead.
    empty_date = date(now.year, now.month, 1) if now.day != 1 else date(now.year, now.month, 2)
    empty_response = client.get(
        f"/calendar/day?year={now.year}&month={now.month}&date={empty_date.isoformat()}"
    )
    assert empty_response.status_code == 200
    assert "Phone" not in empty_response.text


def test_day_with_three_entries_shows_them_all_without_a_popover(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    for name in ("Rent", "Water", "Internet"):
        _create_expense(client, name, "100", channel_id, due_day=12)

    now = today()
    response = client.get("/calendar")
    cell = _day_cell(response.text, date(now.year, now.month, 12).isoformat())
    assert len(BILL_CHIP.findall(cell)) == 3
    assert "cal-more" not in cell


@pytest.mark.usefixtures("start_of_september")
def test_day_with_more_than_three_entries_shows_three_and_the_full_list(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 10, "32000", channel_id)
    now = today()
    target_date = date(now.year, now.month, 12)
    _set_payout_date(template_id, target_date)
    for name in ("Rent", "Water", "Internet"):
        _create_expense(client, name, "100", channel_id, due_day=12)

    response = client.get("/calendar")
    cell = _day_cell(response.text, target_date.isoformat())
    button, details = cell.split("<details", 1)
    # The payout counts toward the three, so one bill is left out of the cell.
    assert button.count("cal-chip-payout") == 1
    assert len(BILL_CHIP.findall(button)) == 2
    assert "Internet" not in button
    assert f"Show all 4 items on {target_date:%B} {target_date.day}" in details
    assert details.count("cal-chip-payout") == 1
    assert len(BILL_CHIP.findall(details)) == 3
    assert "Internet" in details
    # The popover's disclosure control isn't nested in the select button.
    assert "</button>" in button


def test_day_cell_caps_payouts_and_bills_together() -> None:
    day = date(2026, 1, 5)
    payouts = [
        crud.UnsavedPayout(day, 0.0, None, models.PayoutTemplate(payout_day=5)) for _ in range(4)
    ]
    bills = [models.Expense(id=1, name="Rent", amount=1, due_day=5, channel=models.Channel())]

    entry = crud._calendar_day_entry(
        day, {5: bills}, {day: [*payouts]}, {}, set(), date(2025, 1, 1)
    )

    assert len(entry["visible_payouts"]) == 3
    assert entry["visible_bills"] == []
    assert entry["entry_count"] == 5
    assert entry["has_more"] is True


# --- Payment history and one-time expenses -------------------------------


def _cell_for(client: TestClient, day: date) -> str:
    response = client.get(f"/calendar?year={day.year}&month={day.month}")
    assert response.status_code == 200
    return _day_cell(response.text, day.isoformat())


def _detail_for(client: TestClient, day: date) -> str:
    response = client.get(f"/calendar/day?year={day.year}&month={day.month}&date={day}")
    assert response.status_code == 200
    return response.text


def _payments() -> list[tuple[int | None, int, int, int]]:
    with TestingSessionLocal() as db:
        return [
            (p.user_id, p.expense_id, p.year, p.month)
            for p in db.scalars(select(models.ExpensePayment).order_by(models.ExpensePayment.id))
        ]


def _mark_paid(client: TestClient, expense_id: str, paid: bool = True) -> None:
    data = {"paid": "on"} if paid else {}
    assert client.patch(f"/expenses/{expense_id}/paid", data=data).status_code == 200


def test_marking_paid_and_unpaid_writes_and_removes_this_months_record(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    expense_id = _create_expense(client, "Internet", "1699", channel_id, due_day=10)

    freeze_today(date(2026, 9, 20))
    _mark_paid(client, expense_id)
    _mark_paid(client, expense_id)
    september = (TEST_USER_ID, int(expense_id), 2026, 9)
    assert _payments() == [september]

    freeze_today(date(2026, 10, 3))
    _mark_paid(client, expense_id)
    assert _payments() == [september, (TEST_USER_ID, int(expense_id), 2026, 10)]
    _mark_paid(client, expense_id, paid=False)
    assert _payments() == [september]


def test_a_recurring_bill_reads_by_month(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2026, 7, 1))
    expense_id = _create_expense(client, "Internet", "1699", channel_id, due_day=10)
    freeze_today(date(2026, 8, 12))
    _mark_paid(client, expense_id)
    freeze_today(date(2026, 9, 20))

    # July has no record, August was paid, September is late, October is ahead.
    for month, status in ((7, "norecord"), (8, "paid"), (9, "overdue"), (10, "due")):
        cell = _cell_for(client, date(2026, month, 10))
        assert f"cal-chip-{status}" in cell, month
        assert f"cal-dot-{status}" in cell, month
    july = _detail_for(client, date(2026, 7, 10))
    assert "no payment record" in july
    assert "overdue" not in july
    assert "cal-mark-check" in _cell_for(client, date(2026, 8, 10))

    _mark_paid(client, expense_id)
    paid = _cell_for(client, date(2026, 9, 10))
    assert "cal-chip-paid" in paid
    assert "Internet" in paid
    assert ", paid</span>" in paid
    assert "1 paid" in paid
    assert "cal-row-paid" in _detail_for(client, date(2026, 9, 10))


def test_an_unpaid_bill_due_today_or_later_this_month_is_not_overdue(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_expense(client, "Rent", "100", channel_id, due_day=20)
    freeze_today(date(2026, 9, 20))

    assert "cal-chip-due" in _cell_for(client, date(2026, 9, 20))


def test_a_due_day_past_the_months_end_lands_on_its_last_day(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_expense(client, "Rent", "100", channel_id, due_day=31)
    freeze_today(date(2027, 2, 1))

    assert "Rent" in _cell_for(client, date(2027, 2, 28))
    assert "Rent" not in _cell_for(client, date(2027, 2, 27))
    assert "Rent" in _cell_for(client, date(2027, 3, 31))
    assert "Rent" not in _cell_for(client, date(2027, 3, 30))


def test_one_time_expenses_show_on_their_date_past_and_future(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = payout_id()
    freeze_today(date(2026, 9, 20))
    for name, on in (("Shoes", date(2026, 7, 4)), ("Flight", date(2026, 11, 8))):
        response = client.post(
            "/one-time-expenses",
            data={
                "payout_template_id": template_id,
                "name": name,
                "amount": "250",
                "channel_id": channel_id,
                "date": on.isoformat(),
            },
        )
        assert response.status_code == 200

    for name, on in (("Shoes", date(2026, 7, 4)), ("Flight", date(2026, 11, 8))):
        cell = _cell_for(client, on)
        assert name in cell
        assert "cal-chip-once" in cell
        assert ", one-time</span>" in cell
        detail = _detail_for(client, on)
        assert name in detail
        assert "one-time" in detail
    assert "Shoes" not in _cell_for(client, date(2026, 8, 4))


def test_a_full_day_keeps_every_entry_and_puts_paid_bills_last(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2026, 9, 1))
    ids = [_create_expense(client, f"Bill {n}", "1", channel_id, due_day=12) for n in range(12)]
    _mark_paid(client, ids[0])

    cell = _cell_for(client, date(2026, 9, 12))
    button, details = cell.split("<details", 1)
    assert "Bill 0<" not in button
    assert details.count("cal-chip-text") == 12
    assert "Show all 12 items" in details
    assert details.index("Bill 11<") < details.index("Bill 0<")


def test_another_users_expenses_and_records_are_not_shown_or_touched(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 9, 20))
    with TestingSessionLocal() as db:
        other = models.User(email="other@example.com")
        db.add(other)
        db.commit()
        other_id = other.id
        channel = models.Channel(user_id=other_id, name="Theirs", color="#000000")
        db.add(channel)
        db.commit()
        expense = models.Expense(
            user_id=other_id, name="Secret", amount=1, channel_id=channel.id, due_day=10
        )
        db.add(expense)
        db.commit()
        expense_id = str(expense.id)

    assert client.patch(f"/expenses/{expense_id}/paid", data={"paid": "on"}).status_code == 404
    assert _payments() == []
    assert client.delete(f"/expenses/{expense_id}").status_code == 200
    with TestingSessionLocal() as db:
        assert db.get(models.Expense, int(expense_id)) is not None
    assert "Secret" not in _cell_for(client, date(2026, 9, 10))


@pytest.mark.parametrize("wipe", ["expense", "reset", "account"])
def test_payment_records_go_with_their_expense(client: TestClient, wipe: str) -> None:
    channel_id = _create_channel(client, "BPI")
    expense_id = _create_expense(client, "Internet", "1", channel_id, due_day=10)
    _mark_paid(client, expense_id)
    assert len(_payments()) == 1

    with TestingSessionLocal() as db:
        if wipe == "expense":
            crud.delete_expense(db, int(expense_id), TEST_USER_ID)
        elif wipe == "reset":
            crud.reset_user_data(db, TEST_USER_ID)
        else:
            crud.delete_user_and_data(db, TEST_USER_ID)

    assert _payments() == []


def test_orphaned_payment_records_are_assignable() -> None:
    with TestingSessionLocal() as db:
        db.add(models.ExpensePayment(expense_id=1, year=2026, month=9))
        db.commit()
        assert crud.assign_orphans_for_table(db, "expense_payments", TEST_USER_ID) == 1
    assert _payments() == [(TEST_USER_ID, 1, 2026, 9)]


def test_an_unclaimed_record_on_an_owned_expense_is_still_used(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    channel_id = _create_channel(client, "BPI")
    freeze_today(date(2026, 8, 1))
    expense_id = _create_expense(client, "Internet", "1", channel_id, due_day=10)
    freeze_today(date(2026, 9, 20))
    with TestingSessionLocal() as db:
        for month in (8, 9):
            db.add(models.ExpensePayment(expense_id=int(expense_id), year=2026, month=month))
        db.commit()

    assert "cal-chip-paid" in _cell_for(client, date(2026, 8, 10))

    _mark_paid(client, expense_id)
    assert "cal-chip-paid" in _cell_for(client, date(2026, 9, 10))
    assert (TEST_USER_ID, int(expense_id), 2026, 9) in _payments()

    _mark_paid(client, expense_id, paid=False)
    assert _payments() == [(None, int(expense_id), 2026, 8)]


def test_the_assign_orphans_command_claims_payment_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manage_users, "SessionLocal", TestingSessionLocal)
    with TestingSessionLocal() as db:
        db.add(models.ExpensePayment(expense_id=1, year=2026, month=9))
        db.commit()

    manage_users.assign_orphans("test@example.com")

    assert _payments() == [(TEST_USER_ID, 1, 2026, 9)]
