import re
from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id, payout_id, today

# Without the app shell, whose loading skeletons repeat page headings.
FRAGMENT = {"HX-Request": "true"}


pytestmark = pytest.mark.usefixtures("start_of_september")


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(rf'value="{re.escape(name)}">.*?/channels/(\d+)"', response.text, re.DOTALL)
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
    # Periods are listed in ascending payout_day, so the just-created one
    # (highest payout_day among these fixtures) is the last match once more
    # than one exists.
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def _board_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-payout-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_cashflow_page_renders(client: TestClient) -> None:
    response = client.get("/cashflow", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Cash Flow" in response.text
    assert 'id="cashflow-page"' in response.text


def test_expenses_page_no_longer_shows_cash_flow(client: TestClient) -> None:
    response = client.get("/expenses")
    assert response.status_code == 200
    assert 'id="cashflow-page"' not in response.text
    assert "Generate transfers" not in response.text


def _png_bytes() -> bytes:
    # Valid 1x1 transparent PNG.
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360606060000000050001a5f6454000000000"
        "49454e44ae426082"
    )


def test_qr_button_renders_on_a_transfer_to_the_channel(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    client.post(
        "/transfers",
        data={
            "payout_id": _board_id(client),
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "100",
        },
    )
    assert f'data-qr-url="/channels/{b}/qr"' not in client.get("/cashflow").text

    client.patch(
        f"/channels/{b}",
        data={"name": "Channel B", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )

    assert f'data-qr-url="/channels/{b}/qr"' in client.get("/cashflow").text


def test_unfunded_channel_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "0", a)

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "B bill",
            "amount": "500",
            "channel_id": b,
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "1 bank will still be short" in response.text


def test_channel_netting_to_zero_is_not_short(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    client.patch(
        f"/channels/{a}",
        data={"name": "Channel A", "color": "#8a8a8a", "current_amount": "0.30"},
    )
    _create_payout_template(client, 15, "0", a)
    # 0.30 - 0.10 - 0.20 is just below zero in floating point.
    for amount in ("0.10", "0.20"):
        client.post(
            "/expenses",
            data={
                "payout_template_id": payout_id(),
                "name": f"Bill {amount}",
                "amount": amount,
                "channel_id": a,
            },
        )

    response = client.get("/cashflow")

    assert "still be short" not in response.text
    assert "Ends short" not in response.text
    assert "-₱0.00" not in response.text


def test_underfunded_goal_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    client.post(
        "/goal-contributions",
        data={"goal_id": "1", "channel_id": a, "payout_id": _board_id(client), "amount": "400"},
    )

    response = client.get("/cashflow")

    assert response.status_code == 200
    assert "Set aside · ₱400.00 of ₱1,000.00 for this payout" in response.text
    assert "cf-why cf-why-warn" in response.text


def test_fully_funded_goal_has_no_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    # Day 1: the first board is always in the month Cash Flow opens on.
    cycle_id = _create_payout_template(client, 1, "1000", a)
    goal = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    client.post(
        "/goal-contributions",
        data={
            "goal_id": goal_id,
            "channel_id": a,
            "payout_id": board_id(cycle_id),
            "amount": "1000",
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "isn't fully funded" not in response.text


# --- Onboarding nudge (#138) --------------------------------------------------


def test_shows_nudge_when_no_transfers_yet(client: TestClient) -> None:
    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "nudge-banner" in response.text
    assert "Route your money onward" in response.text


def test_nudge_disappears_once_a_transfer_exists(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    board = _board_id(client)

    response = client.post(
        "/transfers",
        data={
            "payout_id": board,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "100",
        },
    )
    assert "nudge-banner" not in response.text


def test_dismissing_nudge_clears_it_even_while_still_empty(client: TestClient) -> None:
    response = client.post("/cashflow/nudge/dismiss")
    assert response.status_code == 200
    assert "nudge-banner" not in response.text

    response = client.get("/cashflow")
    assert "nudge-banner" not in response.text


# --- Month navigation + lazy generation (#240 phase 5b) ----------------------


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year, month + 1) if month < 12 else (year + 1, 1)


def test_month_nav_offers_no_jump_on_the_current_month(
    client: TestClient,
) -> None:
    response = client.get("/cashflow", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Jump to today" not in response.text


def test_month_nav_shows_jump_to_today_when_viewing_another_month(client: TestClient) -> None:
    now = today()
    year, month = _next_month(now.year, now.month)

    response = client.get("/cashflow", params={"year": year, "month": month}, headers=FRAGMENT)
    assert response.status_code == 200
    assert "Jump to today" in response.text


def test_month_nav_prev_next_point_to_adjacent_months(client: TestClient) -> None:
    response = client.get("/cashflow", params={"year": 2026, "month": 6})
    assert response.status_code == 200
    assert "year=2026&amp;month=5" in response.text
    assert "year=2026&amp;month=7" in response.text
    assert "June 2026" in response.text


def test_navigating_to_a_new_future_month_generates_it_with_income_but_no_transfers(
    client: TestClient,
) -> None:
    """Visiting a new month generates its boards, with their income and the
    carry from this one, but never its transfer amounts."""
    now = today()
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, now.day, "1000", a)
    board = _board_id(client)
    client.post(
        "/transfers",
        data={
            "payout_id": board,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "100",
        },
    )

    next_year, next_month = _next_month(now.year, now.month)
    response = client.get("/cashflow", params={"year": next_year, "month": next_month})
    assert response.status_code == 200
    # ...with real income from this new month's own freshly-generated
    # Payout added on top of the 900 (1000 income - 100 transferred out)
    # carried in from this month -- 1000 alone (no new income) would leave
    # it at 900, not 1900.
    assert "1,900.00" in response.text
    # ...but last month's transfer is NOT carried forward -- amounts stay
    # explicit/user-entered per month, only positions copy forward.
    assert 'hx-patch="/transfers/' not in response.text


def test_navigating_back_to_an_existing_month_shows_its_real_unchanged_data(
    client: TestClient,
) -> None:
    """Browsing to a month that already has real, saved data shows it
    exactly as-is -- no ClosedCycle-style snapshot needed, since balances
    are always computed live from real history (see crud._board_ledger)."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)

    db = TestingSessionLocal()
    try:
        payout = db.scalar(select(models.Payout))
        assert payout is not None
        payout.date = date(2026, 3, 15)
        db.commit()
    finally:
        db.close()

    first = client.get("/cashflow", params={"year": 2026, "month": 3})
    assert first.status_code == 200
    assert "Mar 15" in first.text
    assert "1,000.00" in first.text

    # Visiting again returns the exact same already-existing data, not a
    # freshly (re)generated empty month.
    again = client.get("/cashflow", params={"year": 2026, "month": 3})
    assert again.status_code == 200
    assert "Mar 15" in again.text
    assert "1,000.00" in again.text


# --- Lazy generation internals (crud.ensure_payouts_for_month /
# crud.ensure_cash_flow_month, #240 phase 5b) -------------------------------


def test_ensure_payouts_for_month_clamps_day_into_shorter_months() -> None:
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        template = models.PayoutTemplate(
            user_id=TEST_USER_ID,
            income_amount=1000,
            receiving_channel_id=channel.id,
            payout_day=31,
        )
        db.add(template)
        db.commit()

        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 4)  # April has 30 days
        payout = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == template.id)
        )
        assert payout is not None
        assert payout.date == date(2026, 4, 30)

        # Idempotent -- calling again for the same month doesn't create a
        # second Payout for the same template.
        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 4)
        count = db.scalar(
            select(func.count())
            .select_from(models.Payout)
            .where(models.Payout.payout_template_id == template.id)
        )
        assert count == 1
    finally:
        db.close()


def _template(db: Session, channel_id: int, day: int = 15) -> models.PayoutTemplate:
    template = models.PayoutTemplate(
        user_id=TEST_USER_ID, income_amount=1000, receiving_channel_id=channel_id, payout_day=day
    )
    db.add(template)
    db.commit()
    return template


def _board_of_month(db: Session, month: int) -> models.Payout:
    crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, month)
    db.commit()
    payout = db.scalar(select(models.Payout).where(models.Payout.date == date(2026, month, 15)))
    assert payout is not None
    return payout


# --- Auto-attached Goals (#209) -----------------------------------------------


def test_the_very_first_board_of_a_template_has_no_saved_order() -> None:
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        _template(db, channel.id)
        _board_of_month(db, 1)
        assert db.scalars(select(models.ChannelPlacement)).all() == []
    finally:
        db.close()


# --- Recurring expense deducted every month, not just once (#265) -----------


def test_recurring_expense_deducted_from_every_month_not_just_once(
    freeze_today: Callable[[date], None],
) -> None:
    """Regression test for #265: crud._board_ledger used to subtract
    an active recurring Expense's amount from a channel's baseline carry
    exactly once, up front, before the per-month loop -- meaning it
    only ever reduced the very first month's balance, and every later month
    carried that one-time deduction forward without ever being charged for
    the bill again. A recurring bill has to reduce the balance by its full
    amount in *every* month it's active, same as the UI already shows it as
    a node on every month's canvas. Two months of 1000 income with a 200/mo
    recurring expense should net 1600 by month 2's ending balance, not 1800
    (which is what the old once-only deduction produced: 1000 - 200 = 800
    carried into month 2, +1000 income, with no second 200 deducted)."""
    freeze_today(date(2026, 1, 1))  # the bill is added before its first board
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        payout_template = models.PayoutTemplate(
            user_id=TEST_USER_ID,
            income_amount=1000,
            receiving_channel_id=channel.id,
            payout_day=15,
        )
        db.add(payout_template)
        db.flush()

        db.add_all(
            [
                models.Payout(
                    user_id=TEST_USER_ID,
                    payout_template_id=payout_template.id,
                    date=date(2026, 1, 15),
                    income_amount=1000,
                    receiving_channel_id=channel.id,
                ),
                models.Payout(
                    user_id=TEST_USER_ID,
                    payout_template_id=payout_template.id,
                    date=date(2026, 2, 15),
                    income_amount=1000,
                    receiving_channel_id=channel.id,
                ),
            ]
        )
        db.commit()

        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Netflix",
                amount=200,
                channel_id=channel.id,
            ),
            TEST_USER_ID,
        )

        february = crud.list_payouts(db, TEST_USER_ID)[1]
        month_2_balances = {
            c.id: net for c, net in crud.channel_balances(db, february.id, TEST_USER_ID)
        }
        assert month_2_balances[channel.id] == 1600
    finally:
        db.close()
