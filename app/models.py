# Aliased -- OneTimeExpense's own `date` column attribute would otherwise
# shadow this import by the time SQLAlchemy's Mapped[] annotation scanner
# resolves it (it inspects the class's own __dict__, which already holds
# that attribute), raising a MappedAnnotationError at class-definition time.
from datetime import UTC, datetime
from datetime import date as PyDate

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    String,
    UniqueConstraint,
    and_,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class SignupKey(Base):
    """An operator-issued invite key gating /signup -- see CLAUDE.md's "No
    public registration" note. Created via `manage_users.py create-key`."""

    __tablename__ = "signup_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    max_uses: Mapped[int] = mapped_column(default=1)
    use_count: Mapped[int] = mapped_column(default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    avatar_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    avatar_mimetype: Mapped[str | None] = mapped_column(String(50), nullable=True)
    currency_code: Mapped[str] = mapped_column(
        String(3), nullable=False, default="PHP", server_default="PHP"
    )
    timezone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    notify_cash_flow_warnings: Mapped[bool] = mapped_column(default=True)
    # A named accent/gold/rust token set, distinct from light/dark mode (see
    # issue #170) -- validated against crud.PALETTE_KEYS before ever being
    # written, so this column itself doesn't need a CHECK constraint.
    palette: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ledger", server_default="ledger"
    )
    # How many payouts per month the user has configured (see issue #189) --
    # caps how many PayoutTemplate rows crud.create_payout_template will let
    # them create (issue #191). Fully replaces the old cycles_per_month
    # column as of #240 phase 3 (that column was dropped once this one's
    # phase-1 backfill from it was confirmed accurate for every row -- see
    # that migration).
    payouts_per_month: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set by the #271 migration on users whose existing rows it assigned to
    # payouts; cleared for good when they dismiss the "check the payout
    # assignments" notice.
    needs_payout_review: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Set only for a genuinely new account created via resolve_oauth_login()
    # (see issue #171) -- an existing-email auto-link never touches this, and
    # an operator-created row (manage_users.py create) stays NULL forever,
    # same "no forced retroactive flow" precedent as onboarding_completed_at.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Added retroactively for the admin dashboard's "signup date" column
    # (issue #65) -- existing rows get the migration's run time as their
    # value (server_default=now()), not their real signup date, since that
    # was never tracked before this. Documented as a known limitation in
    # the migration rather than trying to backfill a value this app never
    # actually recorded.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    # Plain unique=True above only rejects byte-identical duplicates -- app
    # code always normalizes email to lowercase before read/write (see
    # crud.get_user_by_email/create_user), but this functional index is a
    # DB-level backstop against any write path that forgets to (a raw SQL
    # script, a future admin tool, etc.) -- see issue #71.
    __table_args__ = (Index("ix_users_email_lower", func.lower(email), unique=True),)


class OAuthIdentity(Base):
    """A Google/GitHub identity linked to a User -- see app/routers/oauth.py.
    One User can have identities from both providers (linked automatically
    when a sign-in's verified email matches an existing account)."""

    __tablename__ = "oauth_identities"
    __table_args__ = (UniqueConstraint("provider", "provider_user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    user: Mapped["User"] = relationship()


class Channel(Base):
    __tablename__ = "channels"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    color: Mapped[str] = mapped_column(String(7), default="#8a8a8a")
    channel_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    badge_label: Mapped[str | None] = mapped_column(String(4), nullable=True)
    logo_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    logo_mimetype: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # The bank/e-wallet-provided QR image for paying into this channel (#243)
    # -- an uploaded image like logo_data above, never generated from text.
    qr_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    qr_mimetype: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # User-editable running "Actual" balance, distinct from the fully-recomputed
    # live "Projected" chain -- see issue #162. Seeds the carry-in baseline in
    # _all_channel_balances. Purely user-edited as of #240 phase 5a -- the old
    # "Close this cycle" action that used to increment it automatically (by a
    # cycle's own delta) was removed wholesale along with the rest of the
    # ClosedCycle subsystem.
    current_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)


class PayoutTemplate(Base):
    """A recurring payout definition (formerly "PayoutPeriod", then "Cycle" --
    renamed again in #240 phase 3 to free up "Cycle"/"Payout" to mean only a
    dated occurrence, never the recurring rule) -- an always-editable
    template, not a dated occurrence. The old locked, dated "ClosedCycle"
    snapshot concept (and its "Close this cycle" button/history page) was
    removed wholesale in #240 phase 5a -- there's nothing left to snapshot
    once Cash Flow balances are always computed live from real Payout
    history."""

    __tablename__ = "payout_templates"
    # payout_day is the sole identity/display anchor now that `label` is gone
    # (see issue #189) -- without this, two payout templates could both end
    # up "15th" with no way to tell them apart anywhere they render (see
    # issue #212). NULL user_id (orphaned/seed rows) isn't covered: Postgres
    # treats every NULL as distinct for uniqueness purposes, same as every
    # other UniqueConstraint("user_id", ...) in this file.
    __table_args__ = (UniqueConstraint("user_id", "payout_day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    income_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    receiving_channel_id: Mapped[int | None] = mapped_column(
        ForeignKey("channels.id"), nullable=True
    )
    # Day-of-month this template's payday falls on -- the sole identity/
    # display anchor now that `label` and `display_order` are gone (see issue
    # #189): display is auto-derived via crud.ordinal_label(payout_day)
    # rather than stored as free text, and ordering is by this column rather
    # than a separately-managed manual order. The #134 overdue-dot hint that
    # used to read this (via crud.overdue_cycle_ids) was removed in #240
    # phase 5a along with the rest of the ClosedCycle subsystem it existed
    # to nudge.
    payout_day: Mapped[int] = mapped_column(nullable=False)

    receiving_channel: Mapped[Channel | None] = relationship()


class Payout(Base):
    """A dated occurrence of a PayoutTemplate, one per template per month, and
    one Cash Flow board (#271). Transfer/GoalContribution/ChannelPlacement/
    GoalPlacement/OneTimeExpense all anchor to it; each channel's ending
    balance carries into the next board by (date, payout_day, id)."""

    __tablename__ = "payouts"
    __table_args__ = (UniqueConstraint("payout_template_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    payout_template_id: Mapped[int] = mapped_column(
        ForeignKey("payout_templates.id"), nullable=False
    )
    date: Mapped[PyDate] = mapped_column(nullable=False)
    income_amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    receiving_channel_id: Mapped[int | None] = mapped_column(
        ForeignKey("channels.id"), nullable=True
    )

    payout_template: Mapped["PayoutTemplate"] = relationship()
    receiving_channel: Mapped[Channel | None] = relationship()


class ExpenseCategory(Base):
    """A user-defined tag for grouping Expense rows (e.g. "Utilities",
    "Subscriptions") -- see issue #164. Same shape/ownership pattern as
    Channel, deliberately simpler (no type/logo/balance fields)."""

    __tablename__ = "expense_categories"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    color: Mapped[str] = mapped_column(String(7), default="#8a8a8a")


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    # Which payout pays this bill (#271). Required by the forms; NULL only on
    # legacy/orphaned rows, which count on a month's earliest board.
    payout_template_id: Mapped[int | None] = mapped_column(
        ForeignKey("payout_templates.id"), nullable=True
    )
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_categories.id"), nullable=True
    )
    due_day: Mapped[int | None] = mapped_column(nullable=True)
    # The first pay day of the bill's payout when it was added: months before
    # that one don't deduct it. NULL (older rows) counts in every month.
    counts_from: Mapped[PyDate | None] = mapped_column(nullable=True)
    # Replaces the old plain `paid: bool` (issue #85) -- that marker never
    # expired, so a bill checked off in November was still shown as paid in
    # December with no way to "forget" it short of manually unchecking it.
    # Set together (to whichever real calendar year/month it was marked
    # paid in) when marking paid, cleared together when unmarked; see
    # crud.set_expense_paid/crud.expense_is_paid. An expense reads as paid
    # only when these match *today's* real (year, month) -- see
    # crud.expense_is_paid -- so the marker auto-expires at the next month
    # boundary with zero reset action required (#236).
    paid_year: Mapped[int | None] = mapped_column(nullable=True)
    paid_month: Mapped[int | None] = mapped_column(nullable=True)
    # Paused expenses are excluded from channel_balances() (see
    # _all_channel_balances in crud.py) but the row itself is kept --
    # cancelling a subscription for one cycle shouldn't mean losing its
    # channel/amount/history the way deleting it would. See issue #86.
    active: Mapped[bool] = mapped_column(default=True)

    channel: Mapped[Channel] = relationship()
    category: Mapped[ExpenseCategory | None] = relationship()
    payout_template: Mapped[PayoutTemplate | None] = relationship()


class ExpensePayment(Base):
    """One calendar month in which a recurring Expense was marked paid, so the
    Calendar can show past months. Expense.paid_year/paid_month still decide
    "paid this month"; crud.set_expense_paid writes both.

    The FKs cascade so that code deployed before this table existed can still
    delete an expense or a user."""

    __tablename__ = "expense_payments"
    __table_args__ = (UniqueConstraint("expense_id", "year", "month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    expense_id: Mapped[int] = mapped_column(
        ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False
    )
    year: Mapped[int] = mapped_column(nullable=False)
    month: Mapped[int] = mapped_column(nullable=False)


class OneTimeExpense(Base):
    """A single, non-recurring spend -- same shape as Expense (tied to one
    Channel, subtracted from its channel balance the same way) but with a
    real calendar `date` recording when it happened instead of due_day/paid/
    active, since a one-off has no "next cycle" for those to reset against.
    Rows are never removed by a month changing: the Expenses page just stops
    listing those dated before the current month.

    Anchored to a Payout (#271): the chosen payout template's latest
    occurrence on or before `date`, so the board can sit in the month before
    the one `date` is in. See crud._board_for_date."""

    __tablename__ = "one_time_expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_categories.id"), nullable=True
    )
    date: Mapped[PyDate] = mapped_column(nullable=False)
    # Optional proof of purchase -- see issue #208. Same
    # data-plus-mimetype-column shape as Channel.logo_data/logo_mimetype and
    # User.avatar_data/avatar_mimetype.
    receipt_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    receipt_mimetype: Mapped[str | None] = mapped_column(String(50), nullable=True)

    payout: Mapped[Payout] = relationship()
    channel: Mapped[Channel] = relationship()
    category: Mapped[ExpenseCategory | None] = relationship()


class Transfer(Base):
    __tablename__ = "transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    from_channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    to_channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    # Ticked off on Cash Flow once the user has moved the money.
    sent: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Added by "top up" for an account ending short, so Undo can take it back.
    top_up: Mapped[bool] = mapped_column(default=False, server_default=false())

    payout: Mapped[Payout] = relationship()
    from_channel: Mapped[Channel] = relationship(foreign_keys=[from_channel_id])
    to_channel: Mapped[Channel] = relationship(foreign_keys=[to_channel_id])


class Goal(Base):
    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    target: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    # allocated is freely editable (#238) as well as derived: it's kept
    # equal to starting_allocated + sum(GoalContribution amounts) for this
    # goal, either by crud._recompute_goal_allocated (on a contribution
    # add/edit/delete) or by crud.update_goal re-solving starting_allocated
    # for a direct edit to allocated -- never set ad hoc elsewhere.
    allocated: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    # The running total's non-contribution component: the original seed for
    # a goal that already had real-world progress before being tracked here
    # (#207), plus whatever crud.update_goal has re-solved it to since
    # (#238). Not user-facing on its own -- only `allocated` is shown/edited.
    starting_allocated: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    months: Mapped[int] = mapped_column(default=1)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"), nullable=True)
    round_up_to_hundred: Mapped[bool] = mapped_column(default=False)

    channel: Mapped[Channel | None] = relationship()


class GoalContribution(Base):
    __tablename__ = "goal_contributions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id"), nullable=False)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    sent: Mapped[bool] = mapped_column(default=False, server_default=false())

    goal: Mapped[Goal] = relationship()
    channel: Mapped[Channel] = relationship()
    payout: Mapped[Payout] = relationship()


class ChannelPlacement(Base):
    """A channel's saved place on one payout's map (`sort_order`). The position
    columns are left over from the old drag-and-drop canvas."""

    __tablename__ = "channel_placements"
    __table_args__ = (UniqueConstraint("payout_id", "channel_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    x: Mapped[float] = mapped_column()
    y: Mapped[float] = mapped_column()
    # Set by a canvas Save: the browser never nudges such a card. NULL for
    # positions saved before Save kept them.
    saved_by_user: Mapped[bool | None] = mapped_column()
    # Where the channel's Expenses card was dragged to; NULL means it follows
    # the channel.
    expense_x: Mapped[float | None] = mapped_column()
    expense_y: Mapped[float | None] = mapped_column()
    # Place among the accounts beside it on the map, once the user reorders.
    sort_order: Mapped[int | None] = mapped_column()

    channel: Mapped[Channel] = relationship()


class GoalPlacement(Base):
    """A goal's presence + position on one payout's board."""

    __tablename__ = "goal_placements"
    __table_args__ = (UniqueConstraint("payout_id", "goal_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id"), nullable=False)
    x: Mapped[float] = mapped_column()
    y: Mapped[float] = mapped_column()
    saved_by_user: Mapped[bool | None] = mapped_column()

    goal: Mapped[Goal] = relationship()


class CreditLine(Base):
    __tablename__ = "credit_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    limit: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    used: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"), nullable=True)

    channel: Mapped[Channel | None] = relationship()


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"), nullable=True)

    channel: Mapped[Channel | None] = relationship()


class OnboardingNudge(Base):
    """Per-(user, section) dismissal for the first-visit nudge banners on
    Cash Flow/Goals/Credit/Assets -- see issue #138. Distinct from
    User.onboarding_completed_at (the Channels/Cycles/Expenses
    3-step flow, which this doesn't touch): those three are genuinely
    sequential, these four are independent, so each section is tracked
    separately rather than folded into the same single timestamp. A row's
    mere existence means "dismissed" -- crud.needs_nudge() also checks
    whether the section still has no data, so the banner auto-clears the
    moment either the user dismisses it or adds something, without
    needing to distinguish the two."""

    __tablename__ = "onboarding_nudges"
    __table_args__ = (UniqueConstraint("user_id", "section"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    section: Mapped[str] = mapped_column(String(20), nullable=False)
    dismissed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


# -- Vantage Vista (#400) -----------------------------------------------------
# Shared records get their own tables: a row with no user in the personal ones
# counts as an orphan, which manage_users.py can hand to one person.


class Vista(Base):
    __tablename__ = "vistas"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    invite_token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_on: Mapped[PyDate] = mapped_column(nullable=False)

    current_members: Mapped[list["VistaMember"]] = relationship(
        primaryjoin="and_(VistaMember.vista_id == Vista.id, VistaMember.left_on.is_(None))",
        viewonly=True,
    )


class VistaMember(Base):
    """Someone who is, or was, in a Vista. The row outlives leaving (and account
    deletion) so what they put in stays under their name."""

    __tablename__ = "vista_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    vista_id: Mapped[int] = mapped_column(ForeignKey("vistas.id"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_owner: Mapped[bool] = mapped_column(default=False)
    joined_on: Mapped[PyDate] = mapped_column(nullable=False)
    left_on: Mapped[PyDate | None] = mapped_column(nullable=True)
    # The first month this member pays a part of the shares.
    pays_from: Mapped[PyDate] = mapped_column(nullable=False)

    vista: Mapped[Vista] = relationship()


class VistaAccount(Base):
    __tablename__ = "vista_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    vista_id: Mapped[int] = mapped_column(ForeignKey("vistas.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    account_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # NULL means held jointly.
    holder_id: Mapped[int | None] = mapped_column(ForeignKey("vista_members.id"), nullable=True)
    start_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    qr_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    qr_mimetype: Mapped[str | None] = mapped_column(String(50), nullable=True)

    holder: Mapped[VistaMember | None] = relationship()


class VistaCorrection(Base):
    __tablename__ = "vista_corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("vista_accounts.id"), nullable=False, index=True
    )
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    made_on: Mapped[PyDate] = mapped_column(nullable=False)
    member_id: Mapped[int] = mapped_column(ForeignKey("vista_members.id"), nullable=False)


class VistaItem(Base):
    """A shared bill or goal. `amount` is what it costs each month; a bill also
    has a due day and a goal a target."""

    __tablename__ = "vista_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    vista_id: Mapped[int] = mapped_column(ForeignKey("vistas.id"), nullable=False, index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("vista_accounts.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(4), nullable=False)  # "bill" or "goal"
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    due_day: Mapped[int | None] = mapped_column(nullable=True)
    target: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    starts: Mapped[PyDate] = mapped_column(nullable=False)
    # The first month it no longer counts, once removed.
    ends: Mapped[PyDate | None] = mapped_column(nullable=True)

    account: Mapped[VistaAccount] = relationship()


class VistaSplit(Base):
    """How the default (no item) or one bill or goal is split, from a month on.
    A change waits until every member it lists has accepted it."""

    __tablename__ = "vista_splits"

    id: Mapped[int] = mapped_column(primary_key=True)
    vista_id: Mapped[int] = mapped_column(ForeignKey("vistas.id"), nullable=False, index=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("vista_items.id"), nullable=True)
    # "equal", "percent", "fixed", "per_bill" (default only) or "default" (an
    # item going back to the Vista's).
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)  # pending, active, dropped
    starts: Mapped[PyDate] = mapped_column(nullable=False)
    proposed_by: Mapped[int] = mapped_column(ForeignKey("vista_members.id"), nullable=False)

    shares: Mapped[list["VistaSplitShare"]] = relationship(cascade="all, delete-orphan")


class VistaSplitShare(Base):
    __tablename__ = "vista_split_shares"
    __table_args__ = (UniqueConstraint("split_id", "member_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    split_id: Mapped[int] = mapped_column(ForeignKey("vista_splits.id"), nullable=False)
    member_id: Mapped[int] = mapped_column(ForeignKey("vista_members.id"), nullable=False)
    # A percentage or an amount, by the split's kind; unused when equal.
    value: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    accepted: Mapped[bool] = mapped_column(default=False)
    declined: Mapped[bool] = mapped_column(default=False)


class VistaTransfer(Base):
    """One member's payment into one shared account for one month. The payout
    and account it comes from are that member's own, and private to them."""

    __tablename__ = "vista_transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    vista_id: Mapped[int] = mapped_column(ForeignKey("vistas.id"), nullable=False, index=True)
    member_id: Mapped[int] = mapped_column(
        ForeignKey("vista_members.id"), nullable=False, index=True
    )
    account_id: Mapped[int] = mapped_column(ForeignKey("vista_accounts.id"), nullable=False)
    month: Mapped[PyDate] = mapped_column(nullable=False)
    payout_id: Mapped[int | None] = mapped_column(ForeignKey("payouts.id"), nullable=True)
    from_channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"), nullable=True)
    # Fixed when marked sent; an unsent transfer is worth what is still owed.
    amount: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    sent_on: Mapped[PyDate | None] = mapped_column(nullable=True)
    rejected: Mapped[bool] = mapped_column(default=False)
    reject_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)

    account: Mapped[VistaAccount] = relationship()
    member: Mapped[VistaMember] = relationship()
    items: Mapped[list["VistaTransferItem"]] = relationship(cascade="all, delete-orphan")
    receipts: Mapped[list["VistaReceipt"]] = relationship(cascade="all, delete-orphan")


class VistaTransferItem(Base):
    """What a sent transfer covered."""

    __tablename__ = "vista_transfer_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(
        ForeignKey("vista_transfers.id"), nullable=False, index=True
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("vista_items.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)


class VistaReceipt(Base):
    __tablename__ = "vista_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(
        ForeignKey("vista_transfers.id"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(100), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mimetype: Mapped[str] = mapped_column(String(50), nullable=False)


class VistaBillPayment(Base):
    """A bill marked paid from its shared account for one month."""

    __tablename__ = "vista_bill_payments"
    __table_args__ = (UniqueConstraint("item_id", "month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("vista_items.id"), nullable=False)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("vista_accounts.id"), nullable=False, index=True
    )
    month: Mapped[PyDate] = mapped_column(nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    paid_on: Mapped[PyDate] = mapped_column(nullable=False)


# The spaces a user can switch to, for the menu base.html draws on every page.
User.vista_memberships = relationship(
    VistaMember,
    primaryjoin=and_(VistaMember.user_id == User.id, VistaMember.left_on.is_(None)),
    order_by=VistaMember.id,
    viewonly=True,
)
