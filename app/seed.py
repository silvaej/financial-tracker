from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crud, models, schemas


def _is_empty(db: Session, model: type[Any], user_id: int | None) -> bool:
    return db.scalar(select(func.count()).select_from(model).where(model.user_id == user_id)) == 0


def _seed_channels(db: Session, user_id: int | None) -> None:
    crud.create_channel(
        db,
        schemas.ChannelCreate(name="BPI Payroll", channel_type="Traditional Bank", color="#2f6d4f"),
        user_id,
    )
    crud.create_channel(
        db,
        schemas.ChannelCreate(name="BPI Savings", channel_type="Traditional Bank", color="#3a6ea5"),
        user_id,
    )
    crud.create_channel(
        db, schemas.ChannelCreate(name="GCash", channel_type="E-Wallet", color="#1e88e5"), user_id
    )
    crud.create_channel(
        db, schemas.ChannelCreate(name="Maya", channel_type="E-Wallet", color="#5a4fa0"), user_id
    )
    crud.create_channel(
        db,
        schemas.ChannelCreate(name="UnionBank UNO", channel_type="Digital Bank", color="#d97b29"),
        user_id,
    )
    crud.create_channel(
        db,
        schemas.ChannelCreate(
            name="CIMB Time Deposit", channel_type="Time Deposit", color="#8a8a8a"
        ),
        user_id,
    )
    crud.create_channel(
        db,
        schemas.ChannelCreate(
            name="PayMongo Payouts", channel_type="Payment Gateway", color="#0ea5a5"
        ),
        user_id,
    )
    crud.create_channel(
        db, schemas.ChannelCreate(name="Cash Wallet", channel_type="Cash", color="#7c8a63"), user_id
    )

    crud.create_channel(
        db,
        schemas.ChannelCreate(name="BPI Credit Card", channel_type="Credit Card", color="#a83f28"),
        user_id,
    )
    crud.create_channel(
        db,
        schemas.ChannelCreate(name="RCBC Credit Card", channel_type="Credit Card", color="#c2410c"),
        user_id,
    )


def _channels_by_name(db: Session, user_id: int | None) -> dict[str, models.Channel]:
    return {c.name: c for c in crud.list_channels(db, user_id)}


def _seed_payout_templates(
    db: Session, channels: dict[str, models.Channel], user_id: int | None
) -> None:
    payroll = channels.get("BPI Payroll")
    gateway = channels.get("PayMongo Payouts")
    if payroll is None or gateway is None:
        return
    # Orphaned rows (user_id=None, the only path this actually runs in
    # production -- see CLAUDE.md's Staging section) have no User row to
    # cap against, so create_payout_template's cap only applies when
    # user_id is real (e.g. tests exercising this function directly). Raise
    # it to cover the 3 payout templates seeded below, rather than leaving
    # a real user stuck at the column's default of 1.
    if user_id is not None:
        user = crud.get_user(db, user_id)
        if user is not None and user.payouts_per_month < 3:
            crud.update_payouts_per_month(db, user, 3)
    crud.create_payout_template(
        db,
        schemas.PayoutTemplateCreate(
            payout_day=15, income_amount=32000, receiving_channel_id=payroll.id
        ),
        user_id,
    )
    crud.create_payout_template(
        db,
        schemas.PayoutTemplateCreate(
            payout_day=30, income_amount=32000, receiving_channel_id=payroll.id
        ),
        user_id,
    )
    # "Freelance Payout" no longer has a distinct free-text label (see issue
    # #189) -- day 5 is arbitrary but distinct from the 15th/30th above.
    crud.create_payout_template(
        db,
        schemas.PayoutTemplateCreate(
            payout_day=5, income_amount=18000, receiving_channel_id=gateway.id
        ),
        user_id,
    )


def _payout_templates_by_day(db: Session, user_id: int | None) -> dict[int, models.PayoutTemplate]:
    return {p.payout_day: p for p in crud.list_payout_templates(db, user_id)}


def _goals_by_name(db: Session, user_id: int | None) -> dict[str, models.Goal]:
    return {g.name: g for g in crud.list_goals(db, user_id)}


def _seed_expenses(
    db: Session,
    channels: dict[str, models.Channel],
    payout_templates: dict[int, models.PayoutTemplate],
    user_id: int | None,
) -> None:
    payroll, gcash, maya, unionbank, rcbc_cc = (
        channels.get("BPI Payroll"),
        channels.get("GCash"),
        channels.get("Maya"),
        channels.get("UnionBank UNO"),
        channels.get("RCBC Credit Card"),
    )
    p15, p30, freelance = (
        payout_templates.get(15),
        payout_templates.get(30),
        payout_templates.get(5),
    )
    if (
        payroll is None
        or gcash is None
        or maya is None
        or unionbank is None
        or rcbc_cc is None
        or p15 is None
        or p30 is None
        or freelance is None
    ):
        return

    # p15/p30/freelance no longer parameterize the seeded expenses via a
    # PayoutTemplate FK (Expense dropped that tie in #240 phase 4) -- they're
    # used below only to supply each expense's due_day (via .payout_day), so
    # the new Calendar page (#241) isn't empty out of the box on sample data.
    def expense(name: str, amount: float, channel: models.Channel, due_day: int) -> None:
        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                name=name,
                amount=amount,
                channel_id=channel.id,
                due_day=due_day,
            ),
            user_id,
        )

    expense("Rent", 12000, payroll, p15.payout_day)
    expense("Electricity", 2200, payroll, p15.payout_day)
    expense("Water", 450, payroll, p15.payout_day)
    expense("Car Amortization", 8500, payroll, p15.payout_day)
    expense("Internet", 1699, gcash, p15.payout_day)
    # Deliberately larger than what gets transferred into this card this
    # cycle, so it goes negative and trips the "channel is short" warning.
    expense("Card Annual Fee", 600, rcbc_cc, p15.payout_day)

    expense("Groceries", 6000, gcash, p30.payout_day)
    expense("Phone Plan", 999, gcash, p30.payout_day)
    expense("Gym Membership", 1500, gcash, p30.payout_day)
    expense("Insurance Premium", 3200, payroll, p30.payout_day)
    expense("Streaming Subscriptions", 799, maya, p30.payout_day)

    expense("Tax Reserve", 3600, unionbank, freelance.payout_day)
    expense("Software Subscriptions", 2200, unionbank, freelance.payout_day)


def _seed_goals(db: Session, channels: dict[str, models.Channel], user_id: int | None) -> None:
    savings, maya, timedeposit = (
        channels.get("BPI Savings"),
        channels.get("Maya"),
        channels.get("CIMB Time Deposit"),
    )
    if savings is None or maya is None or timedeposit is None:
        return
    crud.create_goal(
        db,
        schemas.GoalCreate(
            name="Emergency Fund",
            target=150000,
            months=12,
            channel_id=savings.id,
            round_up_to_hundred=True,
        ),
        user_id,
    )
    crud.create_goal(
        db,
        schemas.GoalCreate(
            name="Wedding Fund",
            target=400000,
            months=24,
            channel_id=savings.id,
            round_up_to_hundred=True,
        ),
        user_id,
    )
    crud.create_goal(
        db,
        schemas.GoalCreate(
            name="Vacation Fund",
            target=60000,
            months=8,
            channel_id=maya.id,
            round_up_to_hundred=True,
        ),
        user_id,
    )
    # Not rounded up, and deliberately underfunded below -- shows the
    # "isn't fully funded this payout" warning on the canvas.
    crud.create_goal(
        db,
        schemas.GoalCreate(name="New Laptop", target=70000, months=10, channel_id=timedeposit.id),
        user_id,
    )


# Keyed by payout_day purely for readability/history (these were once each
# template's own separate canvas, pre-#240-phase-5a) -- _seed_canvas now
# merges every day's specs into one combined canvas, since every template
# shares a single CashFlowMonth. Multi-hop chains (Payroll -> Savings ->
# Time Deposit, Gateway -> UnionBank -> Savings/Cash) and funding-source
# pass-throughs (GCash/Maya -> their credit cards) exercise the canvas's
# shortest-path routing and the balance/warning rollups the same way real
# usage would. 5 is the "Freelance Payout" template seeded above.
_TRANSFERS_BY_PAYOUT_DAY: dict[int, list[tuple[str, str, float]]] = {
    15: [
        ("BPI Payroll", "GCash", 5000),
        ("BPI Payroll", "BPI Savings", 3000),
        ("BPI Savings", "CIMB Time Deposit", 1500),
        ("GCash", "BPI Credit Card", 2000),
        ("BPI Payroll", "Maya", 1000),
        ("Maya", "RCBC Credit Card", 500),
    ],
    30: [
        ("BPI Payroll", "GCash", 9000),
        ("BPI Payroll", "BPI Savings", 3000),
        ("BPI Savings", "CIMB Time Deposit", 1500),
        ("GCash", "BPI Credit Card", 2500),
        ("BPI Payroll", "Maya", 1200),
        ("Maya", "RCBC Credit Card", 400),
    ],
    5: [
        ("PayMongo Payouts", "UnionBank UNO", 12000),
        ("UnionBank UNO", "BPI Savings", 3000),
        ("UnionBank UNO", "Cash Wallet", 1000),
    ],
}

# Same per-payout-day keying/merge note as _TRANSFERS_BY_PAYOUT_DAY above:
# (channel name, goal name, amount). Vacation Fund is fed from two different
# channels under two different templates, and Emergency Fund/Wedding Fund
# share a channel -- both common real patterns.
_CONTRIBUTIONS_BY_PAYOUT_DAY: dict[int, list[tuple[str, str, float]]] = {
    15: [
        ("BPI Savings", "Emergency Fund", 2000),
        ("Maya", "Vacation Fund", 800),
        ("CIMB Time Deposit", "New Laptop", 1000),
    ],
    30: [
        ("BPI Savings", "Emergency Fund", 2000),
        ("BPI Savings", "Wedding Fund", 500),
        ("Maya", "Vacation Fund", 800),
        ("CIMB Time Deposit", "New Laptop", 1000),
    ],
    5: [
        ("UnionBank UNO", "Vacation Fund", 1500),
    ],
}


def _seed_canvas(
    db: Session,
    channels: dict[str, models.Channel],
    payout_templates: dict[int, models.PayoutTemplate],
    goals: dict[str, models.Goal],
    user_id: int | None,
) -> None:
    """One combined `save_canvas` call for every template's specs merged
    together -- #240 phase 5a: `save_canvas` always resolves to the single
    current CashFlowMonth now, regardless of which payout_template_id is
    passed, so calling it once per template (the old per-template shape)
    would have each call's delete-and-recreate wipe out the previous
    call's placements/transfers/contributions for that same shared month."""
    transfer_specs = [spec for specs in _TRANSFERS_BY_PAYOUT_DAY.values() for spec in specs]
    contribution_specs = [spec for specs in _CONTRIBUTIONS_BY_PAYOUT_DAY.values() for spec in specs]
    if not payout_templates or not (transfer_specs or contribution_specs):
        return

    transfers = [
        schemas.CanvasTransferIn(
            from_channel_id=channels[from_name].id,
            to_channel_id=channels[to_name].id,
            amount=amount,
        )
        for from_name, to_name, amount in transfer_specs
        if from_name in channels and to_name in channels
    ]
    contributions = [
        schemas.CanvasGoalContributionIn(
            channel_id=channels[channel_name].id, goal_id=goals[goal_name].id, amount=amount
        )
        for channel_name, goal_name, amount in contribution_specs
        if channel_name in channels and goal_name in goals
    ]

    channel_ids = (
        {t.from_channel_id for t in transfers}
        | {t.to_channel_id for t in transfers}
        | {c.channel_id for c in contributions}
    )
    goal_ids = {c.goal_id for c in contributions}

    # #240 phase 5b: save_canvas now takes a real cash_flow_month_id, not a
    # stand-in payout template -- resolve whichever CashFlowMonth the
    # templates seeded above most recently combined into (same pick
    # cashflow_page_data's old "most recent" behavior made, before phase 5b
    # added real navigation; seeding always wants "whatever's freshest",
    # never a lazily-generated brand-new month with no income behind it).
    cash_flow_month_id = crud._most_recent_cash_flow_month_id(db, user_id)
    if cash_flow_month_id is None:
        return

    error = crud.save_canvas(
        db,
        cash_flow_month_id,
        schemas.CanvasSaveIn(
            channel_placements=[
                schemas.CanvasChannelPlacementIn(channel_id=cid, x=0, y=0) for cid in channel_ids
            ],
            goal_placements=[
                schemas.CanvasGoalPlacementIn(goal_id=gid, x=0, y=0) for gid in goal_ids
            ],
            transfers=transfers,
            goal_contributions=contributions,
        ),
        user_id,
    )
    if error:
        raise RuntimeError(f"seed canvas failed: {error}")


def _seed_credit_lines(
    db: Session, channels: dict[str, models.Channel], user_id: int | None
) -> None:
    bpi_cc, rcbc_cc = channels.get("BPI Credit Card"), channels.get("RCBC Credit Card")
    if not (bpi_cc and rcbc_cc):
        return
    crud.create_credit_line(
        db,
        schemas.CreditLineCreate(
            name="BPI Credit Card", limit=100000, used=42000, channel_id=bpi_cc.id
        ),
        user_id,
    )
    # Near its limit, to show what a tight credit line looks like.
    crud.create_credit_line(
        db,
        schemas.CreditLineCreate(
            name="RCBC Credit Card", limit=60000, used=57500, channel_id=rcbc_cc.id
        ),
        user_id,
    )


def _seed_assets(db: Session, channels: dict[str, models.Channel], user_id: int | None) -> None:
    timedeposit = channels.get("CIMB Time Deposit")
    crud.create_asset(
        db, schemas.AssetCreate(name="Stock Portfolio (COL Financial)", amount=85000), user_id
    )
    crud.create_asset(db, schemas.AssetCreate(name="Crypto Wallet", amount=15000), user_id)
    if timedeposit is not None:
        crud.create_asset(
            db,
            schemas.AssetCreate(
                name="Time Deposit Balance", amount=120000, channel_id=timedeposit.id
            ),
            user_id,
        )


def seed_if_empty(db: Session, user_id: int | None) -> None:
    """Insert sample staging data into whichever of this user's tables are currently empty.

    Safe to call repeatedly: already-populated tables are left untouched, so it won't
    clobber real/edited data, but a newly added empty table still gets seeded.
    """
    if _is_empty(db, models.Channel, user_id):
        _seed_channels(db, user_id)
    channels = _channels_by_name(db, user_id)

    if _is_empty(db, models.PayoutTemplate, user_id):
        _seed_payout_templates(db, channels, user_id)
    payout_templates = _payout_templates_by_day(db, user_id)

    if _is_empty(db, models.Expense, user_id):
        _seed_expenses(db, channels, payout_templates, user_id)

    if _is_empty(db, models.Goal, user_id):
        _seed_goals(db, channels, user_id)
    goals = _goals_by_name(db, user_id)

    if _is_empty(db, models.Transfer, user_id):
        _seed_canvas(db, channels, payout_templates, goals, user_id)

    if _is_empty(db, models.CreditLine, user_id):
        _seed_credit_lines(db, channels, user_id)
    if _is_empty(db, models.Asset, user_id):
        _seed_assets(db, channels, user_id)


if __name__ == "__main__":
    from app.database import SessionLocal

    # Seeded as orphaned rows (user_id=None) -- no password login to create a
    # demo account with anymore. Claim this data after your first real
    # OAuth login via `python -m app.manage_users assign-orphans <email>`.
    session = SessionLocal()
    try:
        seed_if_empty(session, None)
    finally:
        session.close()
