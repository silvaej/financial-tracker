"""One user's figures, read once per request.

Entered balances are the truth: anything ticked paid or sent is taken to be in
them already, and the Cash Flow ledger is never read (it adds every board since
the first onto `current_amount`). Nothing here writes, so a month without boards
is worked out in memory.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, models
from app.andy.money import ZERO, cents

CARD_TYPE = "Credit Card"
# Not spending money until the user says so.
SAVINGS_TYPES = frozenset({"Time Deposit", "Investment"})


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    balance: Decimal
    is_card: bool
    spends: bool
    # What is left on the credit lines linked to a card; None without one.
    card_room: Decimal | None = None


@dataclass(frozen=True)
class Income:
    amount: Decimal
    channel_id: int | None


@dataclass(frozen=True)
class Payday:
    """The next pay date and everything arriving on it."""

    date: date
    payout_days: list[int]
    incomes: list[Income]


@dataclass(frozen=True)
class Due:
    """Money an account still has to pay before the payout after next."""

    channel_id: int
    amount: Decimal
    # A bill from one of this month's payouts before the next one.
    earlier: bool


@dataclass(frozen=True)
class Move:
    """A transfer or goal funding (`to_id` None) on the next payday's boards."""

    from_id: int
    to_id: int | None
    amount: Decimal
    sent: bool


@dataclass(frozen=True)
class Snapshot:
    today: date
    accounts: list[Account]
    payouts_per_month: int
    payday: Payday | None = None
    following_date: date | None = None
    dues: list[Due] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)
    # What the goals ask of one payout, none past what a goal still lacks.
    goal_need: Decimal = ZERO
    # The goals ask more in a month than its income leaves after its expenses.
    goals_short: bool = False

    def account(self, channel_id: int) -> Account | None:
        return next((a for a in self.accounts if a.id == channel_id), None)


def load(db: Session, user_id: int) -> Snapshot:
    today = crud.today_for(db, user_id)
    templates = crud.list_payout_templates(db, user_id)
    accounts = _accounts(db, user_id)
    occurrence = crud.next_payout_occurrence(templates, today)
    if occurrence is None:
        return Snapshot(today=today, accounts=accounts, payouts_per_month=0)

    named, pay_date = occurrence
    after = crud.next_payout_occurrence(templates, pay_date + timedelta(days=1))
    assert after is not None  # there are templates
    following_date = after[1]

    boards = [p for p in crud.list_payouts(db, user_id) if p.date == pay_date]
    by_template = {p.payout_template_id: p for p in boards}
    incomes = []
    for template in named:
        # A board keeps its own figures once it exists.
        source = by_template.get(template.id) or template
        incomes.append(Income(cents(source.income_amount), source.receiving_channel_id))

    return Snapshot(
        today=today,
        accounts=accounts,
        payouts_per_month=len(templates),
        payday=Payday(pay_date, [t.payout_day for t in named], incomes),
        following_date=following_date,
        dues=_dues(db, user_id, templates, today, pay_date, following_date),
        moves=_moves(db, user_id, {p.id for p in boards}),
        goal_need=_goal_need(db, user_id, len(templates)),
        goals_short=_goals_short(db, user_id, templates, today),
    )


def _accounts(db: Session, user_id: int) -> list[Account]:
    channels = crud.list_channels(db, user_id)
    prefs = crud.spending_prefs(db, user_id)
    room: dict[int, Decimal] = {}
    for line in crud.list_credit_lines(db, user_id):
        if line.channel_id is not None:
            left = cents(line.limit) - cents(line.used)
            room[line.channel_id] = room.get(line.channel_id, ZERO) + left
    accounts = []
    for channel in channels:
        is_card = channel.channel_type == CARD_TYPE
        spends = not is_card and prefs.get(channel.id, channel.channel_type not in SAVINGS_TYPES)
        accounts.append(
            Account(
                id=channel.id,
                name=channel.name,
                balance=cents(channel.current_amount),
                is_card=is_card,
                spends=spends,
                card_room=room.get(channel.id) if is_card else None,
            )
        )
    return accounts


def _month_board_dates(
    db: Session, user_id: int, templates: list[models.PayoutTemplate], year: int, month: int
) -> dict[int, date]:
    """Each template's board date in a month, earliest first, whether or not
    the board has been made (crud.ensure_payouts_for_month's rule)."""
    starts = crud.template_starts(db, user_id)
    dated = []
    for template in templates:
        on_date = crud.clamp_day_to_month(template.payout_day, year, month)
        if on_date >= starts.get(template.id, on_date):
            dated.append((on_date, template.payout_day, template.id))
    return {template_id: on_date for on_date, _, template_id in sorted(dated)}


def _bills_by_date(
    bills: Iterable[models.Expense], boards: dict[int, date], year: int, month: int
) -> Iterable[tuple[date, models.Expense]]:
    """Each unpaid bill with the board date it comes out of that month."""
    if not boards:
        return
    earliest = next(iter(boards.values()))
    for bill in bills:
        start = bill.counts_from
        if start is not None and (year, month) < (start.year, start.month):
            continue
        if bill.paid_year == year and bill.paid_month == month:
            continue
        template_id = bill.payout_template_id
        yield boards.get(template_id, earliest) if template_id else earliest, bill


def _dues(
    db: Session,
    user_id: int,
    templates: list[models.PayoutTemplate],
    today: date,
    pay_date: date,
    following_date: date,
) -> list[Due]:
    bills = [e for e in crud.list_expenses(db, user_id) if e.active]
    dues = []

    # This month's earlier payouts. Earlier months are never called unpaid.
    this_month = _month_board_dates(db, user_id, templates, today.year, today.month)
    for on_date, bill in _bills_by_date(bills, this_month, today.year, today.month):
        if on_date < pay_date:
            dues.append(Due(bill.channel_id, cents(bill.amount), earlier=True))

    pay_month = _month_board_dates(db, user_id, templates, pay_date.year, pay_date.month)
    for on_date, bill in _bills_by_date(bills, pay_month, pay_date.year, pay_date.month):
        if on_date == pay_date:
            dues.append(Due(bill.channel_id, cents(bill.amount), earlier=False))

    for spend in crud.list_one_time_expenses(db, user_id):
        if today < spend.date < following_date:
            dues.append(Due(spend.channel_id, cents(spend.amount), earlier=False))
    return dues


def _moves(db: Session, user_id: int, board_ids: set[int]) -> list[Move]:
    moves = [
        Move(t.from_channel_id, t.to_channel_id, cents(t.amount), t.sent)
        for t in crud.list_all_transfers(db, user_id)
        if t.payout_id in board_ids
    ]
    stmt = select(models.GoalContribution).where(
        models.GoalContribution.user_id == user_id,
        models.GoalContribution.payout_id.in_(board_ids),
    )
    moves += [Move(c.channel_id, None, cents(c.amount), c.sent) for c in db.scalars(stmt)]
    return moves


def _goal_need(db: Session, user_id: int, payouts_per_month: int) -> Decimal:
    total = 0.0
    for goal in crud.list_goals(db, user_id):
        asks = crud.goal_payout_amount(goal, payouts_per_month)
        total += min(asks, crud.goal_progress(goal)["remaining"])
    return cents(total)


def month_income(
    db: Session, user_id: int, templates: list[models.PayoutTemplate], today: date
) -> Decimal:
    """This month's payouts. A board keeps its own figure once it exists."""
    boards = {
        p.payout_template_id: p
        for p in crud.list_payouts(db, user_id)
        if (p.date.year, p.date.month) == (today.year, today.month)
    }
    return sum((cents((boards.get(t.id) or t).income_amount) for t in templates), ZERO)


def month_expenses(
    db: Session, user_id: int, today: date
) -> list[models.Expense | models.OneTimeExpense]:
    """The bills running this month and the one-time expenses dated in it."""
    month = (today.year, today.month)
    bills: list[models.Expense | models.OneTimeExpense] = [
        e
        for e in crud.list_expenses(db, user_id)
        if e.active
        and (e.counts_from is None or (e.counts_from.year, e.counts_from.month) <= month)
    ]
    return bills + [
        e for e in crud.list_one_time_expenses(db, user_id) if (e.date.year, e.date.month) == month
    ]


def goals_asked(db: Session, user_id: int, payouts_per_month: int) -> tuple[Decimal, int]:
    """What the goals ask of a month, as the Goals page rounds it, and how many
    are still asking."""
    asks = []
    for goal in crud.list_goals(db, user_id):
        monthly = crud.goal_payout_amount(goal, payouts_per_month) * max(payouts_per_month, 1)
        asks.append(min(monthly, crud.goal_progress(goal)["remaining"]))
    return cents(sum(asks)), sum(1 for ask in asks if ask > 0)


def _goals_short(
    db: Session, user_id: int, templates: list[models.PayoutTemplate], today: date
) -> bool:
    left = month_income(db, user_id, templates, today)
    left -= sum((cents(e.amount) for e in month_expenses(db, user_id, today)), ZERO)
    return goals_asked(db, user_id, len(templates))[0] > left
