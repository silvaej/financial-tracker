import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import crud, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id, payout_id, today

# Without the app shell, whose loading skeletons repeat page headings.
FRAGMENT = {"HX-Request": "true"}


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
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def test_overview_empty_state(client: TestClient) -> None:
    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "No goals yet" in response.text
    assert "No credit lines yet" in response.text
    assert "Upcoming" not in response.text


def test_overview_upcoming_expenses_banner(client: TestClient) -> None:
    channel = client.post("/channels", data={"name": "Payroll", "color": "#8a8a8a"})
    channel_id = re.search(r'/channels/(\d+)"', channel.text)
    assert channel_id is not None
    channel_id_str = channel_id.group(1)

    period = client.post("/payout-templates", data={"income_amount": "32000", "payout_day": "15"})
    payout_template_id = re.search(r"/payout-templates/(\d+)", period.text)
    assert payout_template_id is not None

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Meralco",
            "amount": "2500.50",
            "channel_id": channel_id_str,
        },
    )

    response = client.get("/overview")
    assert response.status_code == 200
    assert "Upcoming — 15th" in response.text
    assert "Meralco" in response.text
    assert "2,500.50" in response.text


def test_overview_upcoming_expenses_sorted_by_due_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, 15, "32000", channel_id)

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "No due day",
            "amount": "100",
            "channel_id": channel_id,
        },
    )
    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Due later",
            "amount": "200",
            "channel_id": channel_id,
            "due_day": "20",
        },
    )
    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Due soonest",
            "amount": "300",
            "channel_id": channel_id,
            "due_day": "5",
        },
    )

    response = client.get("/overview")
    assert response.status_code == 200
    text = response.text
    # Expenses without a due_day should sort after ones with one, and among
    # those with a due_day, the soonest (smallest) should come first.
    pos_soonest = text.index("Due soonest")
    pos_later = text.index("Due later")
    pos_no_due_day = text.index("No due day")
    assert pos_soonest < pos_later < pos_no_due_day


def test_overview_no_upcoming_banner_without_cycles(client: TestClient) -> None:
    client.post("/assets", data={"name": "Some Asset", "amount": "100"})

    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Upcoming" not in response.text


def test_overview_kpi_totals(client: TestClient) -> None:
    client.post("/assets", data={"name": "BPI IMI", "amount": "11210.80"})
    client.post("/assets", data={"name": "Maya TD", "amount": "5053.43"})
    client.post(
        "/credit", data={"name": "BPI Blue Mastercard", "limit": "196000", "used": "12367.39"}
    )

    response = client.get("/overview")
    assert response.status_code == 200
    assert "16,264.23" in response.text  # total assets
    assert "12,367.39" in response.text  # total liabilities
    assert "3,896.84" in response.text  # net worth


def test_overview_net_worth_negative_uses_neg_class(client: TestClient) -> None:
    client.post("/assets", data={"name": "Small Asset", "amount": "100"})
    client.post("/credit", data={"name": "Big Card", "limit": "10000", "used": "5000"})

    response = client.get("/overview")
    assert response.status_code == 200
    assert "card-value-neg" in response.text


def _net_worth_card(client: TestClient, assets: str, used: str) -> tuple[str, str]:
    """The net worth card's classes and text for one asset and one credit line."""
    client.post("/assets", data={"name": "Cash", "amount": assets})
    client.post("/credit", data={"name": "Card", "limit": "10000", "used": used})
    response = client.get("/overview")
    assert response.status_code == 200
    match = re.search(
        r'Net worth</div>\s*<div class="(card-value[^"]*)">([^<]*)</div>', response.text
    )
    assert match is not None
    return match.group(1), match.group(2)


def test_overview_net_worth_positive_is_signed_and_accented(client: TestClient) -> None:
    classes, text = _net_worth_card(client, "500", "100")
    assert "card-value-pos" in classes
    assert text.startswith("+") and text.endswith("400.00")


def test_overview_net_worth_below_zero_shows_minus(client: TestClient) -> None:
    classes, text = _net_worth_card(client, "100", "500")
    assert "card-value-neg" in classes
    assert text.startswith("-") and text.endswith("400.00")


def test_overview_net_worth_zero_has_no_sign_or_color(client: TestClient) -> None:
    classes, text = _net_worth_card(client, "0.3", "0.3")
    assert classes.strip() == "card-value"
    assert not text.startswith(("+", "-"))
    assert text.endswith("0.00")


def test_overview_shows_funded_pill_for_completed_goal(client: TestClient) -> None:
    channel = client.post("/channels", data={"name": "Savings", "color": "#8a8a8a"})
    channel_id = re.search(r'/channels/(\d+)"', channel.text)
    assert channel_id is not None
    channel_id_str = channel_id.group(1)

    period = client.post("/payout-templates", data={"income_amount": "0", "payout_day": "15"})
    payout_template_id = re.search(r"/payout-templates/(\d+)", period.text)
    assert payout_template_id is not None
    period_id_str = payout_template_id.group(1)

    goal = client.post(
        "/goals",
        data={
            "name": "Fully Funded",
            "target": "1000",
            "months": "1",
            "channel_id": channel_id_str,
        },
    )
    goal_id = re.search(r'/goals/(\d+)"', goal.text)
    assert goal_id is not None
    goal_id_str = goal_id.group(1)

    client.post(
        "/goal-contributions",
        data={
            "goal_id": goal_id_str,
            "channel_id": channel_id_str,
            "payout_id": board_id(period_id_str),
            "amount": "1000",
        },
    )

    response = client.get("/overview")
    assert response.status_code == 200
    assert 'class="pill pill-gold"' in response.text
    assert "Funded" in response.text


def test_overview_does_not_show_funded_pill_for_incomplete_goal(client: TestClient) -> None:
    client.post("/goals", data={"name": "In Progress", "target": "1000", "months": "1"})

    response = client.get("/overview")
    assert response.status_code == 200
    assert "pill-gold" not in response.text


def test_overview_shows_warn_pill_for_near_limit_credit(client: TestClient) -> None:
    client.post("/credit", data={"name": "Near Limit", "limit": "1000", "used": "850"})

    response = client.get("/overview")
    assert response.status_code == 200
    assert "warn-amber" in response.text
    assert "Near limit" in response.text


def test_overview_shows_warn_pill_for_over_limit_credit(client: TestClient) -> None:
    client.post("/credit", data={"name": "Over Limit", "limit": "1000", "used": "1200"})

    response = client.get("/overview")
    assert response.status_code == 200
    assert "warn-red" in response.text
    assert "Over limit" in response.text


def test_overview_shows_no_cash_flow_warnings_section_when_none(client: TestClient) -> None:
    response = client.get("/overview")
    assert response.status_code == 200
    assert "Cash flow warnings" not in response.text


def test_overview_surfaces_unfunded_channel_warning(client: TestClient) -> None:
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

    response = client.get("/overview")
    assert response.status_code == 200
    assert "Cash flow warnings" in response.text
    desktop = " ".join(re.sub(r"<[^>]+>", " ", response.text).split())
    assert "Channel B goes negative 15th" in desktop
    assert "warn-row-red" in response.text


def test_unknown_section_still_404s(client: TestClient) -> None:
    response = client.get("/nonsense")
    assert response.status_code == 404


def test_paid_expenses_drop_off_the_upcoming_list(client: TestClient) -> None:
    """Regression test for #137: marking an expense paid (#85) didn't remove
    it from Overview's "Upcoming" section or its total, defeating the point
    of marking it paid -- "upcoming" should mean "still owed"."""
    channel_id = _create_channel(client, "Payroll")
    # Today's, so the payout falls in the month the bill is marked paid for.
    _create_payout_template(client, today().day, "32000", channel_id)

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Meralco",
            "amount": "2500.50",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)/paid", create.text)
    assert match is not None
    expense_id = match.group(1)

    response = client.get("/overview")
    assert "Meralco" in response.text

    client.patch(f"/expenses/{expense_id}/paid", data={"paid": "true"})

    response = client.get("/overview")
    assert response.status_code == 200
    assert "Meralco" not in response.text
    assert "expenses due this period" in response.text  # empty-state row, no expenses left unpaid


def test_overview_upcoming_excludes_only_current_month_paid() -> None:
    """Regression test for #236: the upcoming-expenses list excludes a bill
    paid for *this* real calendar month, but would include it again were the
    month different -- simulated directly (rather than waiting for a real
    month to pass) by setting paid_year/paid_month to a month that isn't
    today's, the same way a month boundary rolling over would leave it."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Payroll"), TEST_USER_ID)
        crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(
                payout_day=today().day, income_amount=32000, receiving_channel_id=channel.id
            ),
            TEST_USER_ID,
        )
        expense = crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Meralco",
                amount=2500.50,
                channel_id=channel.id,
            ),
            TEST_USER_ID,
        )

        # Paid for the current real month -- excluded from "upcoming".
        crud.set_expense_paid(db, expense.id, TEST_USER_ID, True)
        data = crud.overview_page_data(db, TEST_USER_ID)
        assert all(e.name != "Meralco" for e in data["upcoming_expenses"])

        # Simulate the calendar having rolled over to a different month
        # without touching the marker at all -- #236's whole point is that
        # nothing has to manually reset it for this to happen.
        db.refresh(expense)
        expense.paid_year = today().year - 1
        expense.paid_month = 1
        db.commit()

        data = crud.overview_page_data(db, TEST_USER_ID)
        assert any(e.name == "Meralco" for e in data["upcoming_expenses"])
    finally:
        db.close()


def _create_category(client: TestClient, name: str, color: str = "#8a8a8a") -> str:
    response = client.post("/expense-categories", data={"name": name, "color": color})
    match = re.search(
        rf'value="{re.escape(name)}">.*?/expense-categories/(\d+)"', response.text, re.DOTALL
    )
    assert match is not None
    return match.group(1)


def test_overview_shows_no_expense_breakdown_when_no_active_expenses(client: TestClient) -> None:
    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Expense breakdown" not in response.text


def test_overview_expense_breakdown_shows_categories_and_uncategorized(
    client: TestClient,
) -> None:
    """Regression test for #165: the pie chart groups active expenses by
    category, with an Uncategorized bucket for category_id IS NULL."""
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, 15, "32000", channel_id)
    category_id = _create_category(client, "Housing", "#2f56e8")

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "18000",
            "channel_id": channel_id,
            "category_id": category_id,
        },
    )
    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Misc",
            "amount": "2000",
            "channel_id": channel_id,
        },
    )

    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Expense breakdown" in response.text
    assert "Housing" in response.text
    assert "Uncategorized" in response.text
    assert "₱20,000.00" in response.text  # center total: 18000 + 2000
    assert "90%" in response.text  # Housing's share
    assert "10%" in response.text  # Uncategorized's share


@pytest.mark.usefixtures("september_2026")
def test_overview_expense_breakdown_includes_one_time_expenses(client: TestClient) -> None:
    """A one-time expense contributes to the pie chart the same as a
    recurring one, combined into the same category bucket."""
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, 15, "32000", channel_id)
    category_id = _create_category(client, "Repairs", "#2f56e8")

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "8000",
            "channel_id": channel_id,
        },
    )
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Aircon Repair",
            "amount": "2000",
            "channel_id": channel_id,
            "category_id": category_id,
            "date": "2026-09-10",
        },
    )

    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Expense breakdown" in response.text
    assert "Repairs" in response.text
    assert "₱10,000.00" in response.text  # center total: 8000 + 2000
    assert "20%" in response.text  # Repairs' share


@pytest.mark.usefixtures("september_2026")
def test_overview_expense_breakdown_shows_only_one_time_expenses(client: TestClient) -> None:
    """Regression check: the pie chart shouldn't require a recurring expense
    to exist -- a one-time expense alone is enough to chart."""
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, 15, "32000", channel_id)

    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )

    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Expense breakdown" in response.text
    assert "₱1,500.00" in response.text


def test_overview_expense_breakdown_excludes_paused_expenses(client: TestClient) -> None:
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, 15, "32000", channel_id)

    create = client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Gym",
            "amount": "1500",
            "channel_id": channel_id,
        },
    )
    match = re.search(r"/expenses/(\d+)/paid", create.text)
    assert match is not None
    expense_id = match.group(1)

    client.patch(f"/expenses/{expense_id}/active", data={"active": "false"})

    response = client.get("/overview", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Expense breakdown" not in response.text


def test_expense_category_breakdown_slices_use_exact_fractions() -> None:
    """Percentages are rounded for display, but the donut's arcs must use the
    exact fractions so it never drifts from the real proportions."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Payroll"), TEST_USER_ID)
        crud.create_payout_template(db, schemas.PayoutTemplateCreate(payout_day=15), TEST_USER_ID)
        category = crud.create_expense_category(
            db, schemas.ExpenseCategoryCreate(name="Housing", color="#2f56e8"), TEST_USER_ID
        )
        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Rent",
                amount=2000,
                channel_id=channel.id,
                category_id=category.id,
            ),
            TEST_USER_ID,
        )
        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()), name="Misc", amount=1000, channel_id=channel.id
            ),
            TEST_USER_ID,
        )

        breakdown = crud.expense_category_breakdown(db, TEST_USER_ID)
        assert breakdown is not None
        assert breakdown["total"] == 3000
        assert [e.name for e in breakdown["entries"]] == ["Housing", "Uncategorized"]
        assert breakdown["entries"][0].pct == 67
        assert breakdown["entries"][1].pct == 33
        # Each slice starts where the last one ended, on the exact fractions.
        assert [e.path for e in breakdown["entries"]] == [
            "M100.00 20.00A80 80 0 1 1 30.72 140.00",
            "M30.72 140.00A80 80 0 0 1 100.00 20.00",
        ]
    finally:
        db.close()


@pytest.mark.usefixtures("september_2026")
def test_expense_category_breakdown_combines_recurring_and_one_time_expenses() -> None:
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Payroll"), TEST_USER_ID)
        category = crud.create_expense_category(
            db, schemas.ExpenseCategoryCreate(name="Repairs", color="#2f56e8"), TEST_USER_ID
        )
        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Rent",
                amount=2000,
                channel_id=channel.id,
                category_id=category.id,
            ),
            TEST_USER_ID,
        )
        crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                payout_template_id=int(payout_id()),
                name="Aircon Repair",
                amount=1000,
                channel_id=channel.id,
                category_id=category.id,
                date=date(2026, 9, 10),
            ),
            TEST_USER_ID,
        )

        breakdown = crud.expense_category_breakdown(db, TEST_USER_ID)
        assert breakdown is not None
        assert breakdown["total"] == 3000
        assert [e.name for e in breakdown["entries"]] == ["Repairs"]
        assert breakdown["entries"][0].total == 3000
    finally:
        db.close()


def test_overview_upcoming_includes_one_time_expenses(client: TestClient) -> None:
    """Regression test for #213: a one-time expense tagged to the next cycle
    already reduces that channel's balance and shows up in "Expense
    breakdown", but was invisible in "Upcoming" -- the two numbers looked
    like they should reconcile and didn't.

    Dated today (payout_day=today.day guarantees the payout template's own
    Payout lands today too, i.e. the same CashFlowMonth) -- #240 phase 5a's
    "Upcoming" widget only shows one-time expenses anchored to the single
    most recent CashFlowMonth."""
    now = today()
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, now.day, "32000", channel_id)

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Recurring bill",
            "amount": "100",
            "channel_id": channel_id,
            "due_day": "20",
        },
    )
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": channel_id,
            "date": now.isoformat(),
        },
    )

    response = client.get("/overview")
    assert response.status_code == 200
    assert "Vet Visit" in response.text
    assert "1,500.00" in response.text
    # Total combines both the recurring and one-time expense.
    assert "1,600.00" in response.text


def test_overview_upcoming_sorts_one_time_expenses_by_date_day(client: TestClient) -> None:
    # The one-time expense's date must fall in the same CashFlowMonth as
    # the payout template's own Payout (#240 phase 5a only shows the single
    # most recent one) -- day 1 of the current month is always <= today.
    now = today()
    channel_id = _create_channel(client, "Payroll")
    _create_payout_template(client, now.day, "32000", channel_id)

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Due later",
            "amount": "200",
            "channel_id": channel_id,
            "due_day": "20",
        },
    )
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Due soonest",
            "amount": "300",
            "channel_id": channel_id,
            "date": now.replace(day=1).isoformat(),
        },
    )

    response = client.get("/overview")
    assert response.status_code == 200
    text = response.text
    assert text.index("Due soonest") < text.index("Due later")


def test_summary_cards_explain_what_they_mean(client: TestClient) -> None:
    """Regression test for #136: the stat cards had no explanation of what
    feeds them (e.g. "Total liabilities" only counts CreditLine.used, not
    Goals or Expenses -- easy to assume otherwise)."""
    response = client.get("/overview")
    assert response.status_code == 200
    assert 'title="Sum of everything on the Assets page' in response.text
    assert "title=\"Sum of what's currently used on your Credit lines" in response.text
    assert 'title="Total assets minus total liabilities' in response.text


def test_overview_cards_stop_short_and_link_to_the_section(client: TestClient) -> None:
    client.post("/channels", data={"name": "Payroll", "color": "#123456"})
    client.post(
        "/payout-templates",
        data={"payout_day": "30", "income_amount": "1000", "receiving_channel_id": "1"},
    )
    for number in range(1, 7):
        client.post("/expense-categories", data={"name": f"Cat{number}", "color": "#123456"})
        client.post(
            "/expenses",
            data={
                "name": f"Bill{number}",
                "amount": str(number),
                "channel_id": "1",
                "payout_template_id": "1",
                "category_id": str(number),
                "due_day": str(number),
            },
        )
    for number in range(1, 5):
        client.post("/goals", data={"name": f"Goal{number} Fund", "target": "100", "months": "1"})
        client.post("/credit", data={"name": f"Card{number}", "limit": "100", "used": "1"})

    page = client.get("/overview", headers={"HX-Request": "true"}).text

    assert page.count('class="ov-up"') == 3
    assert "Total, all 6" in page
    assert "Other (2)" in page and "Cat3" in page
    assert 'aria-label="Cat2,' not in page
    assert "Goal3 Fund" in page and "Goal4 Fund" not in page
    assert "Card3" in page and "Card4" not in page
    for label in ("Cash Flow", "Expenses", "Goals", "Credit"):
        assert f"View all in {label}</a>" in page


def test_the_goals_warning_names_three_then_counts_the_rest() -> None:
    names = ["Emergency Fund", "Wedding Fund", "Vacation Fund", "New Laptop"]

    assert crud._short_goal_names(names) == "Emergency, Wedding, Vacation +1 more"
    assert crud._short_goal_names(names[:2]) == "Emergency, Wedding"


def test_overview_links_swap_the_page_instead_of_reloading_it(client: TestClient) -> None:
    page = client.get("/overview", headers={"HX-Request": "true"}).text
    wrapper = page.split('id="overview-page"')[1].split(">")[0]

    assert 'hx-boost="true"' in wrapper and 'hx-target="#page-content"' in wrapper
    assert "#overview-page a[href]" in client.get("/").text
