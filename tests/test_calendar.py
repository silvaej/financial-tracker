import re
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models
from tests.conftest import TestingSessionLocal, payout_id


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

    today = date.today()
    response = client.get("/calendar")
    assert response.status_code == 200
    cell = _day_cell(response.text, date(today.year, today.month, 5).isoformat())
    assert "Rent" in cell
    assert "cal-chip-bill" in cell


def test_payout_shows_on_its_real_dated_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 10, "32000", channel_id)
    today = date.today()
    target_date = date(today.year, today.month, 15)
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

    today = date.today()
    response = client.get("/calendar")
    cell = _day_cell(response.text, date(today.year, today.month, 7).isoformat())
    assert "Netflix" not in cell


def test_expense_paid_this_month_hidden_in_current_month_but_shown_in_other_month(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "BPI")
    expense_id = _create_expense(client, "Internet", "1699", channel_id, due_day=10)

    paid = client.patch(f"/expenses/{expense_id}/paid", data={"paid": "on"})
    assert paid.status_code == 200

    today = date.today()
    current_month_response = client.get("/calendar")
    current_cell = _day_cell(
        current_month_response.text, date(today.year, today.month, 10).isoformat()
    )
    assert "Internet" not in current_cell

    next_year, next_month = _shift(today.year, today.month, 1)
    other_month_response = client.get(f"/calendar?year={next_year}&month={next_month}")
    assert other_month_response.status_code == 200
    other_cell = _day_cell(other_month_response.text, date(next_year, next_month, 10).isoformat())
    assert "Internet" in other_cell


def test_month_nav_shows_adjacent_month_own_data(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 20, "5000", channel_id)
    today = date.today()
    next_year, next_month = _shift(today.year, today.month, 1)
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

    today = date.today()
    target_date = date(today.year, today.month, 25)
    response = client.get(
        f"/calendar/day?year={today.year}&month={today.month}&date={target_date.isoformat()}"
    )
    assert response.status_code == 200
    assert 'id="calendar-day-detail"' in response.text
    assert "Phone" in response.text
    assert "999" in response.text

    # A day with nothing due/expected renders the empty state instead.
    empty_date = (
        date(today.year, today.month, 1) if today.day != 1 else date(today.year, today.month, 2)
    )
    empty_response = client.get(
        f"/calendar/day?year={today.year}&month={today.month}&date={empty_date.isoformat()}"
    )
    assert empty_response.status_code == 200
    assert "Phone" not in empty_response.text


def test_day_with_three_entries_shows_them_all_without_a_popover(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    for name in ("Rent", "Water", "Internet"):
        _create_expense(client, name, "100", channel_id, due_day=12)

    today = date.today()
    response = client.get("/calendar")
    cell = _day_cell(response.text, date(today.year, today.month, 12).isoformat())
    assert cell.count("cal-chip-bill") == 3
    assert "cal-more" not in cell


def test_day_with_more_than_three_entries_shows_three_and_the_full_list(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "BPI")
    template_id = _create_payout_template(client, 10, "32000", channel_id)
    today = date.today()
    target_date = date(today.year, today.month, 12)
    _set_payout_date(template_id, target_date)
    for name in ("Rent", "Water", "Internet"):
        _create_expense(client, name, "100", channel_id, due_day=12)

    response = client.get("/calendar")
    cell = _day_cell(response.text, target_date.isoformat())
    button, details = cell.split("<details", 1)
    # The payout counts toward the three, so one bill is left out of the cell.
    assert button.count("cal-chip-payout") == 1
    assert button.count("cal-chip-bill") == 2
    assert "Internet" not in button
    assert f"Show all 4 items on {target_date:%B} {target_date.day}" in details
    assert details.count("cal-chip-payout") == 1
    assert details.count("cal-chip-bill") == 3
    assert "Internet" in details
    # The popover's disclosure control isn't nested in the select button.
    assert "</button>" in button


def test_day_cell_caps_payouts_and_bills_together() -> None:
    day = date(2026, 1, 5)
    payouts = [
        crud.UnsavedPayout(day, 0.0, None, models.PayoutTemplate(payout_day=5)) for _ in range(4)
    ]
    bills = [models.Expense(name="Rent", amount=1, due_day=5)]

    entry = crud._calendar_day_entry(day, {5: bills}, {day: [*payouts]}, date(2025, 1, 1))

    assert len(entry["visible_payouts"]) == 3
    assert entry["visible_bills"] == []
    assert entry["entry_count"] == 5
    assert entry["has_more"] is True
