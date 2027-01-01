"""This month in three figures and what needs a look. Reads only."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app import crud, models
from app.andy import snapshot
from app.andy.money import ZERO, cents

# A card this full is worth a warning, as on the Credit page.
CARD_PERCENT = 80


@dataclass(frozen=True)
class Shortfall:
    """Accounts the next pay day's planned moves still leave below zero."""

    date: date
    accounts: list[tuple[str, Decimal]]


@dataclass(frozen=True)
class GoalsOver:
    over: Decimal
    asked: Decimal
    count: int


@dataclass(frozen=True)
class FullCard:
    name: str
    percent: int
    room: Decimal


@dataclass(frozen=True)
class BiggestCost:
    # The category's name, or the expense's own without one.
    label: str
    # The single expense behind it; None when a category adds up several.
    name: str | None
    amount: Decimal
    percent: int


@dataclass(frozen=True)
class Insights:
    income: Decimal
    expenses: Decimal
    shortfall: Shortfall | None
    goals_over: GoalsOver | None
    cards: list[FullCard]
    biggest: BiggestCost | None

    @property
    def left(self) -> Decimal:
        return self.income - self.expenses

    @property
    def headline(self) -> Literal["overspent", "goals_over", "on_track"]:
        if self.left < 0:
            return "overspent"
        return "goals_over" if self.goals_over else "on_track"


def load(db: Session, user_id: int) -> Insights:
    today = crud.today_for(db, user_id)
    templates = crud.list_payout_templates(db, user_id)
    income = snapshot.month_income(db, user_id, templates, today)
    costs = snapshot.month_expenses(db, user_id, today)
    expenses = sum((cents(e.amount) for e in costs), ZERO)
    asked, count = snapshot.goals_asked(db, user_id, len(templates))
    over = asked - (income - expenses)
    return Insights(
        income=income,
        expenses=expenses,
        shortfall=_shortfall(db, user_id, templates, today),
        goals_over=GoalsOver(over, asked, count) if asked and over > 0 else None,
        cards=_full_cards(db, user_id),
        biggest=_biggest(costs, expenses),
    )


def _shortfall(
    db: Session, user_id: int, templates: list[models.PayoutTemplate], today: date
) -> Shortfall | None:
    """From the Cash Flow board of the next pay day, so nothing is said until
    that board exists: a read never makes one."""
    occurrence = crud.next_payout_occurrence(templates, today)
    if occurrence is None:
        return None
    pay_date = occurrence[1]
    boards = [p for p in crud.list_payouts(db, user_id) if p.date == pay_date]
    if not boards:
        return None
    # Balances carry from board to board, so the day's last one holds them all.
    short = [
        (channel.name, -cents(balance))
        for channel, balance in crud.channel_balances(db, boards[-1].id, user_id)
        if cents(balance) < 0
    ]
    return Shortfall(pay_date, short) if short else None


def _full_cards(db: Session, user_id: int) -> list[FullCard]:
    cards = []
    for line in crud.list_credit_lines(db, user_id):
        percent = crud.credit_utilization(line)["pct"]
        if percent >= CARD_PERCENT:
            name = line.channel.name if line.channel else line.name
            room = max(cents(line.limit) - cents(line.used), ZERO)
            cards.append(FullCard(name, round(percent), room))
    return cards


def _biggest(
    costs: list[models.Expense | models.OneTimeExpense], total: Decimal
) -> BiggestCost | None:
    """The category costing most this month; an expense without one stands alone."""
    groups: dict[tuple[str, int], list[models.Expense | models.OneTimeExpense]] = {}
    for cost in costs:
        if cost.category_id is not None:
            key = ("category", cost.category_id)
        else:
            key = (type(cost).__name__, cost.id)
        groups.setdefault(key, []).append(cost)
    if not groups:
        return None

    def amount(rows: list[models.Expense | models.OneTimeExpense]) -> Decimal:
        return sum((cents(e.amount) for e in rows), ZERO)

    rows = max(groups.values(), key=amount)
    category = rows[0].category
    return BiggestCost(
        label=category.name if category else rows[0].name,
        name=rows[0].name if len(rows) == 1 else None,
        amount=amount(rows),
        percent=round(amount(rows) / total * 100),
    )
