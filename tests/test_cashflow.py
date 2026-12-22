import re
from datetime import UTC, date, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from tests.conftest import TEST_USER_ID, TestingSessionLocal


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


def test_cashflow_page_renders(client: TestClient) -> None:
    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Cash Flow" in response.text
    assert 'id="cashflow-page"' in response.text


def test_expenses_page_no_longer_shows_cash_flow(client: TestClient) -> None:
    response = client.get("/expenses")
    assert response.status_code == 200
    assert 'id="cashflow-page"' not in response.text
    assert "Generate transfers" not in response.text


def test_two_payout_templates_sharing_a_month_combine_into_one_section(
    client: TestClient,
) -> None:
    """#240 phase 5a: two payout templates whose Payouts land in the same
    calendar month no longer get two separate Cash Flow sections -- their
    income combines into one shared balance. Both templates' real-dated
    Payouts are forced onto the same explicit month directly (rather than
    relying on today's real date putting two different payout_day values in
    the same month, which isn't reliable near a month boundary) so this is
    deterministic regardless of what day the suite runs on."""
    a = _create_channel(client, "Channel A")
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    cycle_1 = _create_payout_template(client, 15, "1000", a)
    cycle_2 = _create_payout_template(client, 16, "500", a)

    db = TestingSessionLocal()
    try:
        payout_1 = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == int(cycle_1))
        )
        payout_2 = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == int(cycle_2))
        )
        assert payout_1 is not None and payout_2 is not None
        payout_1.date = date(2026, 6, 15)
        payout_2.date = date(2026, 6, 16)
        shared_month = db.scalar(
            select(models.CashFlowMonth).where(
                models.CashFlowMonth.user_id == TEST_USER_ID,
                models.CashFlowMonth.year == 2026,
                models.CashFlowMonth.month == 6,
            )
        )
        if shared_month is None:
            shared_month = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=6)
            db.add(shared_month)
            db.flush()
        # Collapse down to exactly that one CashFlowMonth -- whichever
        # other one(s) create_payout_template made for today's real date
        # would otherwise also exist and (being more recent) win the "most
        # recent month" pick cashflow_page_data makes.
        db.query(models.CashFlowMonth).filter(
            models.CashFlowMonth.user_id == TEST_USER_ID,
            models.CashFlowMonth.id != shared_month.id,
        ).delete()
        db.commit()
    finally:
        db.close()

    client.post(f"/channels/{a}/placement", data={"cycle_id": cycle_1, "x": "0", "y": "0"})

    response = client.get("/cashflow")
    assert response.status_code == 200
    # Exactly one combined section, not two.
    assert response.text.count('class="section-title">June 2026 cash flow') == 1
    # Combined income: 1000 + 500 = 1500, not two separate 1000/500 sections.
    assert "1,500.00" in response.text


def test_new_channel_starts_in_toolbox_not_on_canvas(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert 'class="toolbox-item"' in response.text
    assert f'data-node-id="channel-{a}"' in response.text
    assert f'data-position-url="/channels/{a}/placement"' not in response.text


def test_placing_channel_moves_it_from_toolbox_to_canvas(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    cycle_id = _create_payout_template(client, 15, "1000", a)

    response = client.post(
        f"/channels/{a}/placement", data={"cycle_id": cycle_id, "x": "50", "y": "60"}
    )
    assert response.status_code == 200
    assert f'data-position-url="/channels/{a}/placement"' in response.text
    assert 'data-x="50.0"' in response.text
    assert 'data-y="60.0"' in response.text


def test_unfunded_channel_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "0", a)

    client.post(
        "/expenses",
        data={"name": "B bill", "amount": "500", "channel_id": b},
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Channel B is short this payout" in response.text


def test_underfunded_goal_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Emergency Fund isn't fully funded this payout" in response.text


def test_fully_funded_goal_has_no_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    cycle_id = _create_payout_template(client, 15, "1000", a)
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
            "cycle_id": cycle_id,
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
    cycle_id = _create_payout_template(client, 15, "1000", a)

    response = client.post(
        "/transfers",
        data={
            "cycle_id": cycle_id,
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


def test_one_time_expense_shows_in_channel_expense_breakdown(client: TestClient) -> None:
    """A one-time expense tagged to a channel folds into that channel's
    "Expenses" node breakdown the same way a recurring one does, so the
    canvas stays consistent with the balance it's subtracted from -- see
    crud.cashflow_page_data's comment on all_one_time_expenses.

    Dated today (payout_day=today.day guarantees this template's Payout also
    lands today, i.e. the same CashFlowMonth) -- #240 phase 5a only shows
    the single most recent CashFlowMonth, so a one-time expense dated
    outside it wouldn't appear here at all (that's covered elsewhere)."""
    today = datetime.now(UTC).date()
    a = _create_channel(client, "Channel A")
    cycle_id = _create_payout_template(client, today.day, "1000", a)
    client.post(f"/channels/{a}/placement", data={"cycle_id": cycle_id, "x": "0", "y": "0"})
    client.post(
        "/one-time-expenses",
        data={
            "name": "Aircon Repair",
            "amount": "350",
            "cycle_id": cycle_id,
            "channel_id": a,
            "date": today.isoformat(),
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Aircon Repair" in response.text
    assert "350.00" in response.text
    # The channel's own balance (income - the one-time expense) reflects it too.
    assert "650.00" in response.text
