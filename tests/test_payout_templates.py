import re
from collections.abc import Callable
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app import crud, models, schemas
from app.crud import _most_recent_monthly_occurrence, _next_monthly_occurrence
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_create_payout_template(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": "36100.46",
            "receiving_channel_id": channel_id,
            "payout_day": "15",
        },
    )
    assert response.status_code == 200
    assert "15th" in response.text
    assert "36,100" in response.text


def test_create_payout_template_with_no_channel(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert response.status_code == 200
    assert "30th" in response.text


def test_create_payout_template_rejects_duplicate_payout_day(client: TestClient) -> None:
    """Regression test for #212: two payout templates sharing a payout_day
    used to be allowed and were indistinguishable everywhere they render
    (both "15th")."""
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200

    second = client.post(
        "/payout-templates",
        data={"income_amount": "500", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert second.status_code == 409
    assert "already have a recurring payout on the 15th" in second.json()["detail"]


def test_update_payout_template_rejects_duplicate_payout_day(client: TestClient) -> None:
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    channel_id = _create_channel(client, "BPI")
    client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    other = client.post(
        "/payout-templates",
        data={"income_amount": "500", "receiving_channel_id": channel_id, "payout_day": "30"},
    )
    # Payout templates render ordered by payout_day, so the 30th-of-month
    # template just created is the *last* "/payout-templates/{id}" match,
    # not the first.
    matches = re.findall(r"/payout-templates/(\d+)", other.text)
    assert matches
    other_payout_template_id = matches[-1]

    response = client.patch(
        f"/payout-templates/{other_payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 409
    assert "already have a recurring payout on the 15th" in response.json()["detail"]


def test_update_payout_template_keeping_its_own_payout_day_is_not_a_duplicate(
    client: TestClient,
) -> None:
    """Editing a payout template without changing its payout_day must not
    trip the uniqueness check against itself."""
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 200
    assert "2,000" in response.text


def test_create_payout_template_rejects_missing_payout_day(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": ""},
    )
    assert response.status_code == 422


def test_create_payout_template_rejects_out_of_range_payout_day(client: TestClient) -> None:
    for day in ("0", "32"):
        response = client.post(
            "/payout-templates",
            data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": day},
        )
        assert response.status_code == 422


def test_create_payout_template_rejects_negative_income(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "-100", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert response.status_code == 422


def test_update_payout_template_rejects_negative_income(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "-2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 422


def test_update_payout_template_rejects_missing_payout_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id},
    )
    assert response.status_code == 422


def test_update_payout_template_income(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 200
    assert "2,000" in response.text


def test_update_payout_template_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "20"},
    )
    assert response.status_code == 200
    assert "20th" in response.text


def test_delete_empty_payout_template_succeeds(client: TestClient) -> None:
    create = client.post(
        "/payout-templates",
        data={"income_amount": "0", "receiving_channel_id": "", "payout_day": "22"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)
    assert f'id="edit-payout-template-form-{payout_template_id}"' in create.text

    response = client.delete(f"/payout-templates/{payout_template_id}")
    assert response.status_code == 200
    assert f'id="edit-payout-template-form-{payout_template_id}"' not in response.text


def test_delete_payout_template_with_expense_in_use_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "5000",
            "channel_id": channel_id,
        },
    )

    response = client.delete(f"/payout-templates/{payout_template_id}")
    assert response.status_code == 409
    assert f"/payout-templates/{payout_template_id}" in client.get("/expenses").text


# --- _most_recent_monthly_occurrence (pure function) -------------------------
# Still exercised directly -- create_payout_template uses it to date a
# template's paired Payout, which now feeds CashFlowMonth grouping (#240
# phase 5a) instead of the removed #134 overdue-hint/ClosedCycle subsystem
# that used to be the main consumer of this helper.


def test_most_recent_monthly_occurrence_same_day() -> None:
    assert _most_recent_monthly_occurrence(15, date(2026, 6, 15)) == date(2026, 6, 15)


def test_most_recent_monthly_occurrence_earlier_this_month() -> None:
    assert _most_recent_monthly_occurrence(5, date(2026, 6, 20)) == date(2026, 6, 5)


def test_most_recent_monthly_occurrence_not_yet_this_month_falls_back_to_last_month() -> None:
    assert _most_recent_monthly_occurrence(25, date(2026, 6, 5)) == date(2026, 5, 25)


def test_most_recent_monthly_occurrence_clamps_to_shorter_month() -> None:
    # February 2026 (not a leap year) has 28 days -- day 31 clamps to the 28th.
    assert _most_recent_monthly_occurrence(31, date(2026, 2, 28)) == date(2026, 2, 28)
    # Asking on March 5th, before March's own 31st has occurred, falls back
    # to February's clamped occurrence, not March 31st.
    assert _most_recent_monthly_occurrence(31, date(2026, 3, 5)) == date(2026, 2, 28)


def test_most_recent_monthly_occurrence_wraps_year_boundary() -> None:
    assert _most_recent_monthly_occurrence(31, date(2026, 1, 5)) == date(2025, 12, 31)


# --- Payout-template-count enforcement (#191) --------------------------------


def test_create_payout_template_rejects_once_cap_is_reached(client: TestClient) -> None:
    # A fresh user's payouts_per_month defaults to 1.
    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200

    second = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert second.status_code == 409
    assert "payout" in second.json()["detail"]


def test_update_payouts_per_month_allows_creating_more_payout_templates(
    client: TestClient,
) -> None:
    raise_cap = client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    assert raise_cap.status_code == 200
    assert re.search(r'name="payouts_per_month"[^>]*value="2"', raise_cap.text) is not None

    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200
    second = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert second.status_code == 200


def test_update_payouts_per_month_rejects_less_than_one(client: TestClient) -> None:
    response = client.patch("/payout-templates/count", data={"payouts_per_month": "0"})
    assert response.status_code == 422


def test_add_payout_template_button_disabled_once_cap_is_reached(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert re.search(r'id="add-payout-template-trigger"[^>]*disabled', response.text) is not None


def test_payouts_per_month_is_isolated_per_user() -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_user = crud.get_user(db, other_user_id)
        assert other_user is not None
        crud.update_payouts_per_month(db, other_user, 5)

        # The default test user's own cap (1) is unaffected by the other
        # user's cap (5).
        test_user = crud.get_user(db, TEST_USER_ID)
        assert test_user is not None
        assert test_user.payouts_per_month == 1

        crud.create_payout_template(db, schemas.PayoutTemplateCreate(payout_day=15), TEST_USER_ID)
        with pytest.raises(crud.PayoutTemplateCapExceededError):
            crud.create_payout_template(
                db, schemas.PayoutTemplateCreate(payout_day=30), TEST_USER_ID
            )
    finally:
        db.close()


# --- a new payout starts at its next pay day ---------------------------------


@pytest.mark.parametrize(
    ("day", "today", "expected"),
    [
        (15, date(2026, 6, 15), date(2026, 6, 15)),
        (25, date(2026, 6, 5), date(2026, 6, 25)),
        (5, date(2026, 12, 29), date(2027, 1, 5)),
        (31, date(2026, 2, 5), date(2026, 2, 28)),
    ],
)
def test_next_monthly_occurrence(day: int, today: date, expected: date) -> None:
    assert _next_monthly_occurrence(day, today) == expected


def test_no_board_is_made_for_a_pay_day_before_the_payout_was_added(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 12, 29))
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    for day in ("15", "30"):
        client.post("/payout-templates", data={"payout_day": day, "income_amount": "35000"})

    client.get("/cashflow")
    client.get("/calendar")

    with TestingSessionLocal() as db:
        dates = [p.date for p in crud.list_payouts(db, TEST_USER_ID)]
    assert min(dates) == date(2026, 12, 30)
    assert date(2027, 1, 15) in dates


def test_a_bill_is_not_deducted_before_its_payouts_first_pay_day(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 12, 29))
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    channel_id = _create_channel(client, "BPI")
    for day in ("15", "30"):
        client.post(
            "/payout-templates",
            data={"payout_day": day, "income_amount": "1000", "receiving_channel_id": channel_id},
        )
    with TestingSessionLocal() as db:
        fifteenth, thirtieth = crud.list_payout_templates(db, TEST_USER_ID)
    bill = {"name": "Rent", "amount": "100", "channel_id": channel_id}
    client.post("/expenses", data=bill | {"payout_template_id": str(fifteenth.id)})
    client.get("/cashflow")
    client.get("/cashflow?year=2027&month=1")

    def endings() -> dict[date, float]:
        with TestingSessionLocal() as db:
            ledger = crud._board_ledger(db, TEST_USER_ID)
            return {p.date: ledger.balances[p.id][0][1] for p in ledger.payouts}

    # December's Rent is skipped; January's comes out of the 15th.
    assert endings() == {
        date(2026, 12, 30): 1000,
        date(2027, 1, 15): 1900,
        date(2027, 1, 30): 2900,
    }

    # Moved to a payout that starts sooner before it ever counted: December counts.
    client.patch("/expenses/1", data=bill | {"payout_template_id": str(thirtieth.id)})
    assert endings()[date(2026, 12, 30)] == 900

    # Once it has counted, moving it leaves December alone.
    freeze_today(date(2027, 1, 2))
    client.patch("/expenses/1", data=bill | {"payout_template_id": str(fifteenth.id)})
    assert endings()[date(2026, 12, 30)] == 900


def test_calendar_leaves_a_bill_out_before_it_starts(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 12, 29))
    channel_id = _create_channel(client, "BPI")
    client.post("/payout-templates", data={"payout_day": "15"})
    client.post(
        "/expenses",
        data={
            "name": "Rent",
            "amount": "100",
            "channel_id": channel_id,
            "payout_template_id": payout_id(),
            "due_day": "20",
        },
    )

    december = client.get("/calendar/day?year=2026&month=12&date=2026-12-20").text
    january = client.get("/calendar/day?year=2027&month=1&date=2027-01-20").text

    assert "Rent" not in december
    assert "Rent" in january


def test_update_payout_template_reaches_this_month_but_not_past_ones(
    client: TestClient, freeze_instant: Callable[[datetime], None]
) -> None:
    freeze_instant(datetime(2027, 1, 10, 12, tzinfo=UTC))
    channel_id = _create_channel(client, "Channel A")
    client.post(
        "/payout-templates",
        data={"income_amount": "0", "receiving_channel_id": "", "payout_day": "28"},
    )
    with TestingSessionLocal() as db:
        template = crud.list_payout_templates(db, TEST_USER_ID)[0]
        template_id = template.id
        crud._create_payout(db, template, date(2026, 12, 28))
        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2027, 2)
        db.commit()

    client.patch(
        f"/payout-templates/{template_id}",
        data={"income_amount": "35000", "receiving_channel_id": channel_id, "payout_day": "27"},
    )

    with TestingSessionLocal() as db:
        boards = crud.list_payouts(db, TEST_USER_ID)
        past, *rest = [(b.date, float(b.income_amount), b.receiving_channel_id) for b in boards]
    assert past == (date(2026, 12, 28), 0.0, None)
    assert rest == [
        (date(2027, 1, 27), 35000.0, int(channel_id)),
        (date(2027, 2, 27), 35000.0, int(channel_id)),
    ]
    assert "35,000.00" in client.get("/cashflow").text
