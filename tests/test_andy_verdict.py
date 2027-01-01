from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.andy import snapshot, verdict
from app.seed import seed_if_empty
from tests.conftest import TEST_USER_ID, TestingSessionLocal

# The balances the mockups show on the sample data.
MOCKUP_BALANCES = {
    "BPI Payroll": 24500,
    "BPI Savings": 38000,
    "CIMB Time Deposit": 120000,
    "Cash Wallet": 2000,
    "GCash": 3250,
    "Maya": 1800,
    "PayMongo Payouts": 6000,
    "UnionBank UNO": 5900,
}


@pytest.fixture
def db() -> Session:
    return TestingSessionLocal()


def _sample(db: Session, freeze_today: Callable[[date], None]) -> None:
    """The sample data added early in December, looked at the day before the
    30th's pay."""
    freeze_today(date(2026, 12, 1))
    seed_if_empty(db, TEST_USER_ID)
    for channel in crud.list_channels(db, TEST_USER_ID):
        channel.current_amount = MOCKUP_BALANCES.get(channel.name, 0)
    # Paused in the mockups' sample.
    gym = next(e for e in crud.list_expenses(db, TEST_USER_ID) if e.name == "Gym Membership")
    crud.set_expense_active(db, gym.id, TEST_USER_ID, False)
    prefs = {c.id for c in crud.list_channels(db, TEST_USER_ID) if c.name != "BPI Savings"}
    prefs -= {c.id for c in crud.list_channels(db, TEST_USER_ID) if c.name.startswith("CIMB")}
    crud.set_spending_channels(db, TEST_USER_ID, prefs)
    freeze_today(date(2026, 12, 29))


def _channel(db: Session, name: str, balance: float = 0, kind: str = "E-Wallet") -> int:
    channel = crud.create_channel(
        db, schemas.ChannelCreate(name=name, channel_type=kind), TEST_USER_ID
    )
    channel.current_amount = balance
    db.commit()
    return channel.id


def _payday(db: Session, day: int, income: float, channel_id: int) -> int:
    data = schemas.PayoutTemplateCreate(
        payout_day=day, income_amount=income, receiving_channel_id=channel_id
    )
    user = crud.get_user(db, TEST_USER_ID)
    assert user is not None
    user.payouts_per_month = 4
    return crud.create_payout_template(db, data, TEST_USER_ID).id


def _bill(db: Session, amount: float, channel_id: int, template_id: int) -> int:
    data = schemas.ExpenseCreate(
        name="Bill", amount=amount, channel_id=channel_id, payout_template_id=template_id
    )
    return crud.create_expense(db, data, TEST_USER_ID).id


def _safe(db: Session) -> verdict.SafeToSpend:
    return verdict.safe_to_spend(snapshot.load(db, TEST_USER_ID))


def test_sample_data_gives_the_designs_figures(
    db: Session, freeze_today: Callable[[date], None]
) -> None:
    _sample(db, freeze_today)
    safe = _safe(db)
    assert safe.held == Decimal("43450.00")
    assert safe.next_payout == Decimal("32000.00")
    assert safe.bills == Decimal("10998.00")
    assert safe.earlier_bills == Decimal("30649.00")
    assert safe.card_payments == Decimal("3100.00")
    assert safe.goals == Decimal("14633.33")
    assert safe.total == Decimal("16069.67")
    assert safe.cushion == Decimal("6400.00")
    assert (safe.pay_date, safe.following_date) == (date(2026, 12, 30), date(2027, 1, 5))


@pytest.mark.parametrize(
    ("price", "kind", "left"),
    [
        ("5495", "yes", "10574.67"),
        ("45000", "no", "-28930.33"),
        ("69990", "no", "-53920.33"),
        ("16069.67", "tight", "0.00"),
        ("9669.67", "yes", "6400.00"),
        ("9669.68", "tight", "6399.99"),
        ("16069.68", "no", "-0.01"),
    ],
)
def test_verdict_boundaries(
    db: Session, freeze_today: Callable[[date], None], price: str, kind: str, left: str
) -> None:
    _sample(db, freeze_today)
    figures = snapshot.load(db, TEST_USER_ID)
    account = next(a for a in figures.accounts if a.name == "BPI Payroll")
    answer = verdict.check(figures, Decimal(price), account)
    assert (answer.kind, answer.left) == (kind, Decimal(left))


def test_what_to_do_next(db: Session, freeze_today: Callable[[date], None]) -> None:
    _sample(db, freeze_today)
    figures = snapshot.load(db, TEST_USER_ID)
    accounts = {a.name: a for a in figures.accounts}

    def advice(price: str, name: str) -> verdict.Advice:
        return verdict.check(figures, Decimal(price), accounts[name]).advice

    # BPI Payroll's own bills take all of it; another account has room.
    other = advice("5495", "BPI Payroll")
    assert other.action == "pay_other"
    assert other.account is not None and other.account.name == "PayMongo Payouts"
    assert advice("500", "Cash Wallet").action == "pay"
    assert advice("1000", "BPI Credit Card").action == "card"
    full = advice("3000", "RCBC Credit Card")
    assert (full.action, full.amount) == ("card_full", Decimal("2500.00"))
    saving = advice("69990", "BPI Payroll").plan
    assert saving == verdict.SavingPlan(Decimal("11665"), 2, 6)
    wait = advice("9000", "GCash")
    assert wait.action == "wait"
    assert wait.account is not None and wait.account.name == "BPI Payroll"


def test_four_payouts_a_month_saves_over_eight() -> None:
    plan = verdict.saving_plan(Decimal("69990"), 4)
    assert plan == verdict.SavingPlan(Decimal("8749"), 2, 8)


def test_pay_day_today_counts_it_and_earlier_unpaid_bills(
    db: Session, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 9, 1))
    wallet = _channel(db, "Wallet", 1000)
    first = _payday(db, 5, 500, wallet)
    second = _payday(db, 20, 700, wallet)
    early = _bill(db, 100, wallet, first)
    _bill(db, 50, wallet, second)
    freeze_today(date(2026, 9, 20))

    safe = _safe(db)
    assert safe.pay_date == date(2026, 9, 20)
    assert (safe.next_payout, safe.bills, safe.earlier_bills) == (700, 50, 100)

    crud.set_expense_paid(db, early, TEST_USER_ID, True)
    assert _safe(db).earlier_bills == 0


def test_month_change_skips_last_months_bills_and_makes_no_boards(
    db: Session, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 9, 1))
    wallet = _channel(db, "Wallet", 1000)
    template = _payday(db, 5, 500, wallet)
    _bill(db, 100, wallet, template)
    boards = len(crud.list_payouts(db, TEST_USER_ID))
    freeze_today(date(2026, 10, 10))

    safe = _safe(db)
    # October's bill is still unticked; September's is not called unpaid, and
    # November's comes out of the next payout.
    assert (safe.earlier_bills, safe.bills) == (100, 100)
    assert safe.pay_date == date(2026, 11, 5)
    assert len(crud.list_payouts(db, TEST_USER_ID)) == boards


def test_paused_bills_and_savings_accounts_are_left_out(db: Session) -> None:
    wallet = _channel(db, "Wallet", 1000)
    deposit = _channel(db, "Deposit", 9000, kind="Time Deposit")
    template = _payday(db, 28, 500, wallet)
    paused = _bill(db, 100, wallet, template)
    _bill(db, 40, deposit, template)
    crud.set_expense_active(db, paused, TEST_USER_ID, False)

    safe = _safe(db)
    assert (safe.held, safe.bills) == (1000, 0)


def test_card_counts_the_larger_of_its_bills_and_the_planned_transfer(db: Session) -> None:
    wallet = _channel(db, "Wallet", 5000)
    card = _channel(db, "Card", kind="Credit Card")
    template = _payday(db, 28, 500, wallet)
    _bill(db, 300, card, template)
    assert _safe(db).card_payments == 300

    board = crud.list_payouts(db, TEST_USER_ID)[0]
    transfer = crud.create_transfer(
        db,
        schemas.TransferCreate(
            payout_id=board.id, from_channel_id=wallet, to_channel_id=card, amount=800
        ),
        TEST_USER_ID,
    )
    assert _safe(db).card_payments == 800
    transfer.sent = True
    db.commit()
    assert _safe(db).card_payments == 300


def test_goals_ask_no_more_than_they_lack(db: Session) -> None:
    wallet = _channel(db, "Wallet", 5000)
    _payday(db, 28, 500, wallet)
    crud.create_goal(db, schemas.GoalCreate(name="Nearly", target=1000, months=1), TEST_USER_ID)
    goal = crud.list_goals(db, TEST_USER_ID)[0]
    goal.allocated = 900
    db.commit()
    assert _safe(db).goals == 100


def test_missing_setup(db: Session) -> None:
    assert verdict.missing_setup(snapshot.load(db, TEST_USER_ID)) == "payout"
    deposit = _channel(db, "Deposit", 9000, kind="Investment")
    _payday(db, 28, 500, deposit)
    assert verdict.missing_setup(snapshot.load(db, TEST_USER_ID)) == "account"


def test_only_the_users_own_data_is_read_or_changed(db: Session) -> None:
    other = crud.create_user(db, "other@example.com").id
    theirs = crud.create_channel(db, schemas.ChannelCreate(name="Theirs"), other).id
    crud.set_spending_channels(db, other, set())
    wallet = _channel(db, "Wallet", 1000)

    figures = snapshot.load(db, TEST_USER_ID)
    assert [a.id for a in figures.accounts] == [wallet]
    assert crud.spending_prefs(db, TEST_USER_ID) == {}
    with pytest.raises(crud.OwnershipError):
        crud.set_spending_channels(db, TEST_USER_ID, {theirs})


@pytest.mark.parametrize("how", ["channel", "reset", "user"])
def test_andys_rows_go_with_their_owner(db: Session, how: str) -> None:
    wallet = _channel(db, "Wallet")
    crud.set_spending_channels(db, TEST_USER_ID, {wallet})
    db.add(models.AndySettings(user_id=TEST_USER_ID))
    db.commit()

    if how == "channel":
        crud.delete_channel(db, wallet, TEST_USER_ID)
    elif how == "reset":
        crud.reset_user_data(db, TEST_USER_ID)
    else:
        crud.delete_user_and_data(db, TEST_USER_ID)

    assert db.query(models.AndyChannelPref).count() == 0
    assert db.query(models.AndySettings).count() == (1 if how == "channel" else 0)
