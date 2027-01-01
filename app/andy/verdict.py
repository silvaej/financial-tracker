"""Safe to spend, and whether a purchase fits in it. Pure functions of a
Snapshot; the wording lives elsewhere."""

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.andy.money import ZERO, cents
from app.andy.snapshot import Account, Snapshot

# "Tight" leaves less than this share of the next payout: the savings share of
# the 50-30-20 rule.
CUSHION_SHARE = Decimal("0.20")
# A purchase saved as a goal is spread over about this many payouts.
SAVING_PAYOUTS = 6

Kind = Literal["yes", "tight", "no"]


@dataclass(frozen=True)
class SafeToSpend:
    held: Decimal
    next_payout: Decimal
    bills: Decimal
    earlier_bills: Decimal
    card_payments: Decimal
    goals: Decimal
    cushion: Decimal
    pay_date: date
    payout_days: list[int]
    following_date: date

    @property
    def total(self) -> Decimal:
        return (
            self.held
            + self.next_payout
            - self.bills
            - self.earlier_bills
            - self.card_payments
            - self.goals
        )


@dataclass(frozen=True)
class SavingPlan:
    per_payout: Decimal
    months: int
    payouts: int


@dataclass(frozen=True)
class Advice:
    """What to do next.

    save: set money aside (`plan`). card: it goes on the card. card_full: the
    card hasn't room. pay: the chosen account covers it. pay_other: `account`
    covers it instead. wait: buy once the payout lands in `account`.
    """

    action: Literal["save", "card", "card_full", "pay", "pay_other", "wait"]
    account: Account | None = None
    amount: Decimal = ZERO
    plan: SavingPlan | None = None


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    price: Decimal
    # Safe to spend less the price; below zero is what the user is short.
    left: Decimal
    safe: SafeToSpend
    pay_with: Account
    advice: Advice


def missing_setup(snapshot: Snapshot) -> Literal["payout", "account"] | None:
    """What the user has to add before there can be a verdict."""
    if snapshot.payday is None:
        return "payout"
    if not any(a.spends for a in snapshot.accounts):
        return "account"
    return None


def safe_to_spend(snapshot: Snapshot) -> SafeToSpend:
    assert snapshot.payday is not None and snapshot.following_date is not None
    payday = snapshot.payday
    spending = {a.id for a in snapshot.accounts if a.spends}
    cards = {a.id for a in snapshot.accounts if a.is_card}

    held = sum((a.balance for a in snapshot.accounts if a.spends), ZERO)
    arriving = sum((i.amount for i in payday.incomes if i.channel_id in spending), ZERO)
    bills = sum(
        (d.amount for d in snapshot.dues if d.channel_id in spending and not d.earlier), ZERO
    )
    earlier = sum((d.amount for d in snapshot.dues if d.channel_id in spending and d.earlier), ZERO)

    # Per card, the larger of what's charged to it and what is set to be sent.
    card_payments = ZERO
    for card_id in cards:
        charged = sum((d.amount for d in snapshot.dues if d.channel_id == card_id), ZERO)
        planned = sum((m.amount for m in snapshot.moves if m.to_id == card_id and not m.sent), ZERO)
        card_payments += max(charged, planned)

    # Money leaving the spending accounts for goals or savings on this payday.
    saving = [
        m
        for m in snapshot.moves
        if m.from_id in spending and m.to_id not in spending and m.to_id not in cards
    ]
    sent = sum((m.amount for m in saving if m.sent), ZERO)
    unsent = sum((m.amount for m in saving if not m.sent), ZERO)
    goals = max(snapshot.goal_need - sent, unsent, ZERO)

    income = sum((i.amount for i in payday.incomes), ZERO)
    return SafeToSpend(
        held=held,
        next_payout=arriving,
        bills=bills,
        earlier_bills=earlier,
        card_payments=card_payments,
        goals=goals,
        cushion=cents(income * CUSHION_SHARE),
        pay_date=payday.date,
        payout_days=payday.payout_days,
        following_date=snapshot.following_date,
    )


def saving_plan(price: Decimal, payouts_per_month: int) -> SavingPlan:
    months = math.ceil(SAVING_PAYOUTS / payouts_per_month)
    payouts = months * payouts_per_month
    return SavingPlan(Decimal(math.ceil(price / payouts)), months, payouts)


def free_in(snapshot: Snapshot, account: Account) -> Decimal:
    """An account's balance after its own bills."""
    return account.balance - sum(
        (d.amount for d in snapshot.dues if d.channel_id == account.id), ZERO
    )


def verdict_for(left: Decimal, cushion: Decimal) -> Kind:
    return "no" if left < 0 else "tight" if left < cushion else "yes"


def check(snapshot: Snapshot, price: Decimal, pay_with: Account) -> Verdict:
    """Only call with `missing_setup(snapshot)` None."""
    safe = safe_to_spend(snapshot)
    left = safe.total - price
    kind = verdict_for(left, safe.cushion)
    return Verdict(kind, price, left, safe, pay_with, _advice(snapshot, kind, price, pay_with))


def _advice(snapshot: Snapshot, kind: Kind, price: Decimal, pay_with: Account) -> Advice:
    if kind == "no":
        return Advice("save", plan=saving_plan(price, snapshot.payouts_per_month))
    if pay_with.is_card:
        room = pay_with.card_room
        if room is not None and price > room:
            return Advice("card_full", account=pay_with, amount=room)
        return Advice("card", account=pay_with, amount=price)
    if pay_with.spends and free_in(snapshot, pay_with) >= price:
        return Advice("pay", account=pay_with)
    spending = [a for a in snapshot.accounts if a.spends]
    most = max(spending, key=lambda a: free_in(snapshot, a))
    if free_in(snapshot, most) >= price:
        return Advice("pay_other", account=most, amount=free_in(snapshot, most))
    assert snapshot.payday is not None
    # The biggest income that lands in a spending account, if any does.
    landing = [i for i in snapshot.payday.incomes if i.channel_id in {a.id for a in spending}]
    income = max(landing, key=lambda i: i.amount, default=None)
    if income is None or income.channel_id is None:
        return Advice("save", plan=saving_plan(price, snapshot.payouts_per_month))
    return Advice("wait", account=snapshot.account(income.channel_id), amount=income.amount)
