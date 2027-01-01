"""The four ways Andy talks. Only the wording differs: every figure and verdict
is worked out before a personality is looked at."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Persona:
    key: str
    name: str
    sub: str
    hello: str
    # This month's headline: within income but short for goals, within both,
    # or expenses past income.
    goals_over: str
    on_track: str
    overspent: str
    yes: str
    # Takes {cushion} and {date}.
    tight: str
    no: str
    # Opens the example reply when the example can't be bought.
    refusal: str


PERSONAS: dict[str, Persona] = {
    persona.key: persona
    for persona in (
        Persona(
            key="straight",
            name="Straight talker",
            sub="Short and to the point",
            hello="What do you want to know?",
            goals_over="You’re spending within your income, "
            "but your goals ask for more than is left.",
            on_track="You’re spending within your income, and your goals fit in what’s left.",
            overspent="Your expenses are more than your income this month.",
            yes="Your bills and goals for this payout stay covered.",
            tight="Bills and goals stay covered, with under {cushion} for surprises.",
            no="It costs more than you can safely spend before {date}.",
            refusal="Not right now.",
        ),
        Persona(
            key="encouraging",
            name="Encourager",
            sub="Upbeat, and looks for a way",
            hello="Hi! What can we work on today?",
            goals_over="Good news: you’re spending less than you earn. "
            "Your goals just need a little more room.",
            on_track="Good news: you’re spending less than you earn, and your goals fit.",
            overspent="Let’s work on this: your expenses are more than your income this month.",
            yes="Nice one. Your bills and goals for this payout stay covered.",
            tight="You can do this. Bills and goals stay covered, with under {cushion} to spare.",
            no="Not yet, but you can get there. It’s more than you can safely spend before {date}.",
            refusal="Not yet, but you can get there.",
        ),
        Persona(
            key="coach",
            name="Coach",
            sub="Strict about goals and spending",
            hello="Let’s look at the numbers. What do you need?",
            goals_over="You earn more than you spend, but your goals aren’t fully covered. "
            "Fix that first.",
            on_track="Your income covers your expenses and goals. Keep it that way.",
            overspent="You’re spending more than you earn. Fix that first.",
            yes="Covered. Buy it only if you need it.",
            tight="Covered, but under {cushion} is left for surprises. Think twice.",
            no="Skip it for now. It’s more than you can safely spend before {date}.",
            refusal="Skip it for now.",
        ),
        Persona(
            key="playful",
            name="Playful",
            sub="Light, with a bit of humor",
            hello="Hey there! What’s the money question?",
            goals_over="Your income is beating your expenses. "
            "Your goals, though, are asking for seconds.",
            on_track="Your income is beating your expenses, and your goals are well fed.",
            overspent="Your expenses are outrunning your income this month.",
            yes="Treat yourself. Your bills and goals for this payout stay covered.",
            tight="It fits, but only just. Under {cushion} is left for surprises.",
            no="Your wallet says not today. It’s more than you can safely spend before {date}.",
            refusal="Your wallet says not today.",
        ),
    )
}
DEFAULT = "straight"


def get(key: str) -> Persona:
    return PERSONAS.get(key, PERSONAS[DEFAULT])
