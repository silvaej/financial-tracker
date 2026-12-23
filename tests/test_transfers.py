import re
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    # Channels are listed alphabetically, so grabbing the first "/channels/{id}"
    # match in the page breaks once more than one channel exists. Anchor the
    # match to this channel's own row by starting from its name input.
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


def _cash_flow_month_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-cash-flow-month-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def _place_channel(client: TestClient, cash_flow_month_id: str, channel_id: str) -> None:
    response = client.post(
        f"/channels/{channel_id}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "0", "y": "0"},
    )
    assert response.status_code == 200


def test_create_update_delete_transfer(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    _place_channel(client, cash_flow_month_id, a)
    _place_channel(client, cash_flow_month_id, b)

    create = client.post(
        "/transfers",
        data={
            "cash_flow_month_id": cash_flow_month_id,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "300",
        },
    )
    assert create.status_code == 200
    match = re.search(r'data-edge-id="transfer-(\d+)"', create.text)
    assert match is not None
    transfer_id = match.group(1)

    updated = client.patch(f"/transfers/{transfer_id}", data={"amount": "400"})
    assert updated.status_code == 200

    deleted = client.delete(f"/transfers/{transfer_id}")
    assert deleted.status_code == 200


def test_create_transfer_rejects_zero_or_negative_amount(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    _place_channel(client, cash_flow_month_id, a)
    _place_channel(client, cash_flow_month_id, b)

    for amount in ("0", "-300"):
        response = client.post(
            "/transfers",
            data={
                "cash_flow_month_id": cash_flow_month_id,
                "from_channel_id": a,
                "to_channel_id": b,
                "amount": amount,
            },
        )
        assert response.status_code == 422


def test_update_transfer_rejects_zero_or_negative_amount(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    _place_channel(client, cash_flow_month_id, a)
    _place_channel(client, cash_flow_month_id, b)

    create = client.post(
        "/transfers",
        data={
            "cash_flow_month_id": cash_flow_month_id,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "300",
        },
    )
    match = re.search(r'data-edge-id="transfer-(\d+)"', create.text)
    assert match is not None
    transfer_id = match.group(1)

    response = client.patch(f"/transfers/{transfer_id}", data={"amount": "-400"})
    assert response.status_code == 422


def test_channel_balances_reflect_income_transfers_and_expenses(client: TestClient) -> None:
    """Worked example: A receives 1000 income, sends 300 to B.
    A also has a 100 expense, B has a 50 expense.
    Expected: A net = 1000 - 300 - 100 = 600. B net = 300 - 50 = 250.
    """
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    _place_channel(client, cash_flow_month_id, a)
    _place_channel(client, cash_flow_month_id, b)

    client.post(
        "/transfers",
        data={
            "cash_flow_month_id": cash_flow_month_id,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "300",
        },
    )
    client.post(
        "/expenses",
        data={
            "name": "A bill",
            "amount": "100",
            "channel_id": a,
        },
    )
    client.post(
        "/expenses",
        data={
            "name": "B bill",
            "amount": "50",
            "channel_id": b,
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "600.00" in response.text
    assert "250.00" in response.text


def test_cashflow_canvas_shows_channel_nodes_with_balances(
    client: TestClient,
) -> None:
    """B has a 500 expense and no income/transfers yet, so its canvas node
    should show a -500.00 balance; A (the receiving channel) should show
    its untouched 1000 income.
    """
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    _place_channel(client, cash_flow_month_id, a)
    _place_channel(client, cash_flow_month_id, b)

    client.post(
        "/expenses",
        data={"name": "B bill", "amount": "500", "channel_id": b},
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert f'data-node-id="channel-{a}"' in response.text
    assert f'data-node-id="channel-{b}"' in response.text
    assert "1,000.00" in response.text
    assert "-₱500.00" in response.text


def test_channel_balances_carry_forward_across_many_cash_flow_months() -> None:
    """Regression test for #67 (exponential-time recursion in the balance
    calculation) -- re-targeted for #240 phase 5a: chaining now happens
    across calendar CashFlowMonths, not across PayoutTemplates sharing one
    month (those combine into a single step now, see cashflow_page_data).
    Builds 9 distinct CashFlowMonths directly (not through the real
    day-of-month-relative-to-today flow that create_payout_template uses --
    that would put every template's Payout in whichever 1-2 real months are
    near "today", not 9 distinct ones), each with its own income/transfer,
    then checks every month's `channel_balances()` output against an
    independent, hand-written step-by-step simulation. Also cross-checks
    `cashflow_page_data()`'s combined-month entry for the *last* of these 9
    months (passed explicitly -- #240 phase 5b navigates by (year, month),
    it doesn't just show whatever's most recent any more) against that same
    single-month `channel_balances()` entry point."""
    db = TestingSessionLocal()
    try:
        channel_a = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        channel_b = crud.create_channel(db, schemas.ChannelCreate(name="Channel B"), TEST_USER_ID)
        # Every manually-built Payout below needs an owning PayoutTemplate
        # FK -- built directly (not crud.create_payout_template) so it
        # doesn't also create its own real-dated Payout/CashFlowMonth and
        # disturb the 9 manually-built months below.
        template = models.PayoutTemplate(
            user_id=TEST_USER_ID, income_amount=0, receiving_channel_id=channel_a.id, payout_day=1
        )
        db.add(template)
        db.flush()

        month_count = 9
        months: list[models.CashFlowMonth] = []
        incomes = []
        transfer_amounts = []
        expense_a_amounts = []
        expense_b_amount = 25.0  # constant, alongside the varying amounts below

        for i in range(1, month_count + 1):
            income = 1000.0 + i * 10
            incomes.append(income)
            transfer_amount = 150.0 + i * 5
            transfer_amounts.append(transfer_amount)

            # Months chronologically ascending (year=2026, month=i keeps
            # this test's carry-forward simulation below in the same order
            # these are built in).
            cash_flow_month = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=i)
            db.add(cash_flow_month)
            db.flush()
            months.append(cash_flow_month)

            db.add(
                models.Payout(
                    user_id=TEST_USER_ID,
                    payout_template_id=template.id,
                    date=date(2026, i, 1),
                    income_amount=income,
                    receiving_channel_id=channel_a.id,
                )
            )
            db.add(
                models.Transfer(
                    cash_flow_month_id=cash_flow_month.id,
                    from_channel_id=channel_a.id,
                    to_channel_id=channel_b.id,
                    amount=transfer_amount,
                    user_id=TEST_USER_ID,
                )
            )

            expense_a = 40.0 + i
            expense_a_amounts.append(expense_a)
            crud.create_expense(
                db,
                schemas.ExpenseCreate(
                    name=f"A bill {i}",
                    amount=expense_a,
                    channel_id=channel_a.id,
                ),
                TEST_USER_ID,
            )
            crud.create_expense(
                db,
                schemas.ExpenseCreate(
                    name=f"B bill {i}",
                    amount=expense_b_amount,
                    channel_id=channel_b.id,
                ),
                TEST_USER_ID,
            )
        db.commit()

        # Expense no longer ties to one PayoutTemplate (#240 phase 4) -- every
        # recurring expense applies to every month it's active, unconditionally
        # (#265), regardless of which iteration of this test's loop happened to
        # create it -- so every one of the 9 months below is charged the full
        # current set of active expenses for that channel, every time, not a
        # one-time deduction spread/hidden across the whole history.
        total_expense_a = sum(expense_a_amounts)
        total_expense_b = expense_b_amount * month_count

        # Independent step-by-step simulation -- not calling any of crud's
        # carry-in logic -- that the balances below are checked against.
        carry_a = 0.0
        carry_b = 0.0
        expected: list[tuple[float, float]] = []
        for i in range(month_count):
            net_a = carry_a + incomes[i] - transfer_amounts[i] - total_expense_a
            net_b = carry_b + transfer_amounts[i] - total_expense_b
            expected.append((net_a, net_b))
            carry_a, carry_b = net_a, net_b

        for i, cash_flow_month in enumerate(months):
            balances = {
                c.id: net for c, net in crud.channel_balances(db, cash_flow_month.id, TEST_USER_ID)
            }
            assert balances[channel_a.id] == pytest.approx(expected[i][0])
            assert balances[channel_b.id] == pytest.approx(expected[i][1])

        # cashflow_page_data for this specific last month -- its
        # balance_by_channel/carry_in must agree with that last month's
        # channel_balances() and the second-to-last month's ending balance,
        # respectively -- both code paths share the same O(n) internal
        # computation.
        page_data = crud.cashflow_page_data(db, TEST_USER_ID, year=2026, month=month_count)
        assert len(page_data["payout_data"]) == 1
        entry = page_data["payout_data"][0]
        assert entry["balance_by_channel"][channel_a.id] == pytest.approx(expected[-1][0])
        assert entry["balance_by_channel"][channel_b.id] == pytest.approx(expected[-1][1])
        assert entry["carry_in"][channel_a.id] == pytest.approx(expected[-2][0])
        assert entry["carry_in"][channel_b.id] == pytest.approx(expected[-2][1])
    finally:
        db.close()


def test_cashflow_page_data_completes_quickly_with_many_periods() -> None:
    """Perf-sanity regression test for #67: before the fix, computing N
    periods' balances was exponential (each period re-deriving every prior
    period from scratch), so ~20 periods would hang the request. Asserts the
    whole page's data assembly -- which used to redo this exponential work
    three times per period -- stays comfortably fast."""
    db = TestingSessionLocal()
    try:
        channel_a = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        channel_b = crud.create_channel(db, schemas.ChannelCreate(name="Channel B"), TEST_USER_ID)
        user = crud.get_user(db, TEST_USER_ID)
        assert user is not None
        crud.update_payouts_per_month(db, user, 20)

        for i in range(1, 21):
            period = crud.create_payout_template(
                db,
                schemas.PayoutTemplateCreate(
                    payout_day=i, income_amount=1000, receiving_channel_id=channel_a.id
                ),
                TEST_USER_ID,
            )
            # Whichever real (year, month) this template's own Payout landed
            # in (near a real month boundary, not every payout_day 1-20
            # necessarily lands in the same month as every other) -- the
            # CashFlowMonth already exists by this point (create_payout_
            # template ensures it), so this just resolves its id.
            payout = db.scalar(
                select(models.Payout).where(models.Payout.payout_template_id == period.id)
            )
            assert payout is not None
            cash_flow_month = crud._get_or_create_cash_flow_month(
                db, TEST_USER_ID, payout.date.year, payout.date.month
            )
            crud.create_transfer(
                db,
                schemas.TransferCreate(
                    cash_flow_month_id=cash_flow_month.id,
                    from_channel_id=channel_a.id,
                    to_channel_id=channel_b.id,
                    amount=200,
                ),
                TEST_USER_ID,
            )
            crud.create_expense(
                db,
                schemas.ExpenseCreate(
                    name=f"bill {i}",
                    amount=30,
                    channel_id=channel_b.id,
                ),
                TEST_USER_ID,
            )

        start = time.perf_counter()
        crud.cashflow_page_data(db, TEST_USER_ID)
        elapsed = time.perf_counter() - start
        assert elapsed < 2.0, (
            f"cashflow_page_data took {elapsed:.2f}s for 20 periods -- likely exponential again"
        )
    finally:
        db.close()
