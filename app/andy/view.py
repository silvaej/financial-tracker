"""What the Andy page shows: the figures as labelled rows, and the sentences
around a verdict and this month's insights. `personas.py` words what differs
by personality."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from app import crud, schemas
from app.andy import insights, personas, snapshot, verdict
from app.andy.money import ZERO, cents

# The starting questions that answer with this month's insights.
QUESTIONS = {
    "month": "How am I doing this month?",
    "spending": "Where is my money going?",
    "goals": "Am I on track for my goals?",
}
# The example the personality dialog previews.
SAMPLE_PRICE = Decimal("69990")
NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")

TITLES = {"yes": "Yes, you can afford it", "tight": "Yes, but it’s tight", "no": "Not right now"}


@dataclass(frozen=True)
class Warning:
    tone: str
    title: str
    detail: str
    link: str
    url: str


@dataclass(frozen=True)
class Month:
    topic: str
    question: str
    line: str
    income: str
    expenses: str
    left: str
    overspent: bool
    warnings: list[Warning]


@dataclass(frozen=True)
class Answer:
    kind: verdict.Kind
    title: str
    line: str
    name: str
    price: str
    price_value: str
    pay_with: str
    channel_id: int
    until: str
    rows: list[tuple[str, str]]
    left_label: str
    left: str
    note: str
    # "Save as a goal" when it can't be bought, "Add as expense" when it can.
    action_label: str
    action_url: str


def money(amount: Decimal, symbol: str) -> str:
    return f"{'-' if amount < 0 else ''}{symbol}{abs(amount):,.2f}"


def _day(value: date) -> str:
    return f"{value:%b} {value.day}"


def _when(pay_date: date, today: date) -> str:
    if pay_date == today:
        return "today"
    if pay_date == today + timedelta(days=1):
        return "tomorrow"
    return f"on the {crud.ordinal_label(pay_date.day)}"


def _rows(safe: verdict.SafeToSpend, payout_label: str, symbol: str) -> list[tuple[str, str]]:
    def less(amount: Decimal) -> str:
        return money(-amount, symbol) if amount else money(ZERO, symbol)

    due = " & ".join(crud.ordinal_label(day) for day in safe.payout_days)
    return [
        ("In spending accounts", money(safe.held, symbol)),
        (payout_label, "+" + money(safe.next_payout, symbol)),
        (f"Bills due on the {due}", less(safe.bills)),
        ("Unpaid earlier bills", less(safe.earlier_bills)),
        ("Card payments", less(safe.card_payments)),
        ("Goals this payout", less(safe.goals)),
    ]


def _line(answer: verdict.Verdict, persona: personas.Persona, symbol: str) -> str:
    lines = {"yes": persona.yes, "tight": persona.tight, "no": persona.no}
    return lines[answer.kind].format(
        cushion=money(answer.safe.cushion, symbol), date=_day(answer.safe.following_date)
    )


def _card_warning(figures: snapshot.Snapshot, price: Decimal) -> str:
    cards = [a for a in figures.accounts if a.is_card]
    if not cards:
        return ""
    if all(a.card_room is not None and a.card_room < price for a in cards):
        subject = {1: "Your card has no", 2: "Neither card has"}.get(
            len(cards), "None of your cards has"
        )
        return f"{subject} room for it. "
    return "Putting it on a card would be borrowing. "


def _note(figures: snapshot.Snapshot, answer: verdict.Verdict, symbol: str) -> str:
    advice, pay_with = answer.advice, answer.pay_with
    account = advice.account.name if advice.account else ""
    amount = money(max(advice.amount, ZERO), symbol)
    if advice.plan is not None:
        plan = advice.plan
        months = f"{plan.months} month{'' if plan.months == 1 else 's'}"
        note = _card_warning(figures, answer.price) if answer.kind == "no" else ""
        note += (
            f"To save for it, set aside {money(plan.per_payout, symbol)} a payout "
            f"for {plan.payouts} payouts ({months})."
        )
        if figures.goals_short:
            note += " Your goals already ask for more than is left, so they would slow down."
        return note
    if advice.action == "card":
        return f"This adds {amount} to your {account}. Keep that much ready for the bill."
    if advice.action == "card_full":
        return f"{account} only has {amount} of room. Pay from a bank account instead."
    if advice.action == "pay":
        return f"{account} can cover this today."
    if advice.action == "pay_other":
        return (
            f"{pay_with.name} doesn’t have enough free after its bills. "
            f"Pay from {account}, which has {amount} free."
        )
    pay_date = answer.safe.pay_date
    if pay_date == figures.today:
        payout = f"today’s {amount} payout"
    elif pay_date == figures.today + timedelta(days=1):
        payout = f"tomorrow’s {amount} payout"
    else:
        payout = f"the {amount} payout on {_day(pay_date)}"
    return f"Wait for {payout} to reach {account}, then buy it."


def _action(
    db: Session, user_id: int, figures: snapshot.Snapshot, answer: verdict.Verdict, name: str
) -> tuple[str, str]:
    price = f"{answer.price:.2f}"
    if answer.kind == "no":
        plan = verdict.saving_plan(answer.price, figures.payouts_per_month)
        query = {"add": "goal", "name": name, "target": price, "months": plan.months}
        return "Save as a goal", "/goals?" + urlencode(query)

    # The payout whose pay day came last covers a purchase made today.
    templates = crud.list_payout_templates(db, user_id)
    current = max(
        templates,
        key=lambda t: crud.most_recent_monthly_occurrence(t.payout_day, figures.today),
    )
    query = {
        "add": "one-time-expense",
        "name": name,
        "amount": price,
        "channel_id": answer.pay_with.id,
        "payout_template_id": current.id,
        "date": figures.today.isoformat(),
    }
    return "Add as expense", "/expenses?" + urlencode(query)


def answer_for(
    db: Session,
    user_id: int,
    figures: snapshot.Snapshot,
    purchase: schemas.PurchaseCheck,
    symbol: str,
    persona: personas.Persona,
) -> Answer:
    """Only call with `verdict.missing_setup(figures)` None."""
    pay_with = figures.account(purchase.channel_id)
    if pay_with is None:
        raise crud.OwnershipError("channel not found.")
    result = verdict.check(figures, cents(purchase.amount), pay_with)
    safe = result.safe
    payout_label = f"Payout {_when(safe.pay_date, figures.today)}"
    action_label, action_url = _action(db, user_id, figures, result, purchase.name)
    return Answer(
        kind=result.kind,
        title=TITLES[result.kind],
        line=_line(result, persona, symbol),
        name=purchase.name,
        price=money(result.price, symbol),
        price_value=f"{result.price:.2f}",
        pay_with=pay_with.name,
        channel_id=pay_with.id,
        until=f"Until your {_day(safe.following_date)} payout",
        rows=[*_rows(safe, payout_label, symbol), ("This item", money(-result.price, symbol))],
        left_label="Short by" if result.kind == "no" else "Left over",
        left=money(abs(result.left), symbol),
        note=_note(figures, result, symbol),
        action_label=action_label,
        action_url=action_url,
    )


def _warnings(found: insights.Insights, today: date, symbol: str) -> list[Warning]:
    warnings = []
    if found.shortfall:
        accounts = found.shortfall.accounts
        noun = "account" if len(accounts) == 1 else "accounts"
        warnings.append(
            Warning(
                "rust",
                f"{len(accounts)} {noun} will still be short {_when(found.shortfall.date, today)}",
                ", ".join(f"{name} {money(amount, symbol)}" for name, amount in accounts) + ".",
                "Fix on Cash Flow",
                "/cashflow",
            )
        )
    if found.goals_over:
        goals = found.goals_over
        count = NUMBERS[goals.count] if goals.count < len(NUMBERS) else str(goals.count)
        asks = "goal asks" if goals.count == 1 else f"{count} goals ask"
        warnings.append(
            Warning(
                "gold",
                f"Goals are {money(goals.over, symbol)} over this month",
                f"Your {asks} for {money(goals.asked, symbol)} a month.",
                "Review goals",
                "/goals",
            )
        )
    for card in found.cards:
        warnings.append(
            Warning(
                "gold",
                f"{card.name} is at {card.percent}%",
                f"Only {money(card.room, symbol)} of room is left."
                if card.room
                else "No room is left.",
                "View credit",
                "/credit",
            )
        )
    if found.biggest:
        cost = found.biggest
        subject = f"{cost.name} is" if cost.name else f"{cost.label} adds up to"
        warnings.append(
            Warning(
                "accent",
                f"{cost.label} is your biggest cost",
                f"{subject} {money(cost.amount, symbol)}, {cost.percent}% of monthly expenses.",
                "View expenses",
                "/expenses",
            )
        )
    return warnings


def month_for(
    db: Session, user_id: int, topic: str, symbol: str, persona: personas.Persona
) -> Month:
    found = insights.load(db, user_id)
    lines = {
        "overspent": persona.overspent,
        "goals_over": persona.goals_over,
        "on_track": persona.on_track,
    }
    return Month(
        topic=topic,
        question=QUESTIONS[topic],
        line=lines[found.headline],
        income=money(found.income, symbol),
        expenses=money(found.expenses, symbol),
        left=money(found.left, symbol),
        overspent=found.left < 0,
        warnings=_warnings(found, crud.today_for(db, user_id), symbol),
    )


def _samples(figures: snapshot.Snapshot, symbol: str) -> dict[str, str]:
    """Each personality's reply about the example phone, on the user's figures."""
    safe = verdict.safe_to_spend(figures)
    left = safe.total - SAMPLE_PRICE
    kind = verdict.verdict_for(left, safe.cushion)
    samples = {}
    for persona in personas.PERSONAS.values():
        if kind == "no":
            samples[persona.key] = (
                f"{persona.refusal} You’re {money(-left, symbol)} short "
                f"before {_day(safe.following_date)}."
            )
        else:
            line = persona.yes if kind == "yes" else persona.tight
            samples[persona.key] = line.format(cushion=money(safe.cushion, symbol))
    return samples


def page_data(
    db: Session,
    user_id: int,
    symbol: str,
    purchase: schemas.PurchaseCheck | None = None,
    topic: str | None = None,
) -> dict[str, Any]:
    settings = crud.andy_settings(db, user_id)
    persona = personas.get(settings.persona if settings else personas.DEFAULT)
    figures = snapshot.load(db, user_id)
    missing = verdict.missing_setup(figures)
    channels = crud.list_channels(db, user_id)
    spends = {a.id for a in figures.accounts if a.spends}
    cards = {a.id for a in figures.accounts if a.is_card}

    looking: list[tuple[str, str]] = []
    safe_total: Decimal | None = None
    if missing is None:
        safe = verdict.safe_to_spend(figures)
        when = "today" if safe.pay_date == figures.today else None
        label = f"Payout {when or 'on the ' + crud.ordinal_label(safe.pay_date.day)}"
        looking = _rows(safe, label, symbol)
        safe_total = safe.total

    default = crud.add_form_defaults(
        channels, crud.list_payout_templates(db, user_id), figures.today
    )
    return {
        "missing": missing,
        "looking": looking,
        "safe_total": safe_total,
        "safe_label": None if safe_total is None else money(safe_total, symbol),
        "pay_channels": [c for c in channels if c.id in spends or c.id in cards],
        "default_channel_id": default["default_channel_id"],
        "account_rows": [
            {"channel": c, "spends": c.id in spends} for c in channels if c.id not in cards
        ],
        "persona": persona,
        "note": settings.note if settings else "",
        "consented": bool(settings and settings.consented_at),
        "personas": list(personas.PERSONAS.values()),
        "samples": _samples(figures, symbol) if missing is None else {},
        "sample_price": money(SAMPLE_PRICE, symbol),
        "month": month_for(db, user_id, topic, symbol, persona) if topic else None,
        "answer": (
            answer_for(db, user_id, figures, purchase, symbol, persona)
            if purchase is not None and missing is None
            else None
        ),
    }
