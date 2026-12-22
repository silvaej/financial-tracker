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
    # User-editable running "Actual" balance, distinct from the fully-recomputed
    # live "Projected" chain -- see issue #162. Seeds the carry-in baseline in
    # _all_channel_balances and is incremented (by a period's own delta, not its
    # full carried net) when a payout cycle is closed.
    current_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)


class PayoutTemplate(Base):
    """A recurring payout definition (formerly "PayoutPeriod", then "Cycle" --
    renamed again in #240 phase 3 to free up "Cycle"/"Payout" to mean only a
    dated occurrence, never the recurring rule) -- an always-editable
    template, not a dated occurrence. See ClosedCycle below for the locked,
    dated snapshot of one occurrence of a PayoutTemplate (ClosedCycle itself
    keeps its name -- it's deleted wholesale in #240 phase 4, not renamed)."""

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
    # than a separately-managed manual order. Still also used as a hint by
    # crud.overdue_cycle_ids to flag templates whose payday has passed with
    # no closed cycle recorded since (issue #134).
    payout_day: Mapped[int] = mapped_column(nullable=False)

    receiving_channel: Mapped[Channel | None] = relationship()


class Payout(Base):
    """A dated occurrence of a PayoutTemplate. Not yet referenced by any
    other model or wired into any route/crud function beyond its paired
    1:1 FK target -- this is pure additive schema prep from #240 phase 1;
    later phases give it its own independent lifecycle (e.g. monthly
    generation) instead of staying 1:1 with its PayoutTemplate."""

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
    payout_template_id: Mapped[int] = mapped_column(
        ForeignKey("payout_templates.id"), nullable=False
    )
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_categories.id"), nullable=True
    )
    due_day: Mapped[int | None] = mapped_column(nullable=True)
    # A simple manually-maintained marker ("did I pay this bill"), not tied
    # to a specific closed cycle -- Expense rows are perpetual templates with
    # no dated-cycle concept (see issue #84), so this doesn't auto-reset at
    # the start of a new cycle; the user checks it off, then unchecks it
    # themselves next cycle. See issue #85.
    paid: Mapped[bool] = mapped_column(default=False)
    # Paused expenses are excluded from channel_balances() (see
    # _all_channel_balances in crud.py) but the row itself is kept --
    # cancelling a subscription for one cycle shouldn't mean losing its
    # channel/amount/history the way deleting it would. See issue #86.
    active: Mapped[bool] = mapped_column(default=True)

    payout_template: Mapped[PayoutTemplate] = relationship()
    channel: Mapped[Channel] = relationship()
    category: Mapped[ExpenseCategory | None] = relationship()


class OneTimeExpense(Base):
    """A single, non-recurring spend -- same shape as Expense (tied to one
    PayoutTemplate + Channel, subtracted from that payout template's channel
    balance the same way) but with a real calendar `date` recording when it
    happened instead of due_day/paid/active, since a one-off has no "next
    cycle" for those to reset against. The Expenses page's "Clear all" wipes
    every row a user has via crud.clear_one_time_expenses, rather than a
    per-row paid marker."""

    __tablename__ = "one_time_expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    # Repointed from cycles.id to payouts.id in #240 phase 2 -- there is
    # exactly one Payout per Cycle until a later phase introduces monthly
    # generation, so this is still effectively "the cycle" for now.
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

    payout: Mapped["Payout"] = relationship()
    channel: Mapped[Channel] = relationship()
    category: Mapped[ExpenseCategory | None] = relationship()

    # Back-compat accessors for routers/templates that still read `.cycle`/
    # `.cycle_id` directly off this model (app/routers/export.py,
    # app/templates/partials/expenses_page.html) rather than through crud.py
    # -- #240 phase 2 only repoints the stored FK, it deliberately does not
    # widen scope to touch those call sites (see CLAUDE.md/task notes on that
    # phase's "behavior-neutral" constraint), and #240 phase 3's Cycle ->
    # PayoutTemplate rename doesn't widen it either -- these keep their
    # `cycle`/`cycle_id` names on purpose. Safe since payout_id<->
    # payout_template_id stays 1:1 until a later phase of #240 introduces
    # monthly generation.
    @property
    def cycle(self) -> "PayoutTemplate":
        return self.payout.payout_template

    @property
    def cycle_id(self) -> int:
        return self.payout.payout_template_id


class Transfer(Base):
    __tablename__ = "transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Repointed from cycles.id to payouts.id in #240 phase 2 -- see
    # OneTimeExpense.payout_id's comment above for why this is still 1:1
    # with the owning PayoutTemplate for now.
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    from_channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    to_channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)

    payout: Mapped["Payout"] = relationship()
    from_channel: Mapped[Channel] = relationship(foreign_keys=[from_channel_id])
    to_channel: Mapped[Channel] = relationship(foreign_keys=[to_channel_id])

    # Back-compat accessor -- see OneTimeExpense.cycle's comment above.
    # app/routers/export.py's export_transfers reads `.cycle` directly.
    @property
    def cycle(self) -> "PayoutTemplate":
        return self.payout.payout_template


class Goal(Base):
    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    target: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    allocated: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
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
    # Repointed from cycles.id to payouts.id in #240 phase 2 -- see
    # OneTimeExpense.payout_id's comment above.
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)

    goal: Mapped[Goal] = relationship()
    channel: Mapped[Channel] = relationship()
    payout: Mapped["Payout"] = relationship()


class ChannelPlacement(Base):
    """A channel's presence + position on one specific cycle's canvas.

    No row for a given (cycle_id, channel_id) means that channel isn't on
    that cycle's canvas -- it shows up in the toolbox instead."""

    __tablename__ = "channel_placements"
    __table_args__ = (UniqueConstraint("payout_id", "channel_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Repointed from cycles.id to payouts.id in #240 phase 2 -- see
    # OneTimeExpense.payout_id's comment above.
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), nullable=False)
    x: Mapped[float] = mapped_column()
    y: Mapped[float] = mapped_column()

    channel: Mapped[Channel] = relationship()


class GoalPlacement(Base):
    """A goal's presence + position on one specific cycle's canvas."""

    __tablename__ = "goal_placements"
    __table_args__ = (UniqueConstraint("payout_id", "goal_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Repointed from cycles.id to payouts.id in #240 phase 2 -- see
    # OneTimeExpense.payout_id's comment above.
    payout_id: Mapped[int] = mapped_column(ForeignKey("payouts.id"), nullable=False)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id"), nullable=False)
    x: Mapped[float] = mapped_column()
    y: Mapped[float] = mapped_column()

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


class ClosedCycle(Base):
    """A locked, dated snapshot of one occurrence of a Cycle -- see issue
    #84 (originally "PayoutCycle", renamed in #190 to free up "Cycle" to
    mean only the recurring definition, never a historical snapshot). Cycle
    itself stays a perpetual, always-editable template (per CLAUDE.md's
    Domain section); closing a cycle here doesn't touch or clear the live
    cycle's transfers/expenses, it just records what channel_balances()
    computed at that moment so a later edit to the live template can't
    silently overwrite the only record that ever existed. Deliberately no
    FK to Channel for the receiving channel (see ClosedCycleBalance below)
    -- a snapshot is a historical fact and shouldn't block deleting a
    channel used only in old history, or need updating if that channel is
    later renamed/recolored. `payout_day` is denormalized (not read live off
    Cycle) for the same reason -- a later edit to the live cycle's day
    shouldn't retroactively change what a historical snapshot displays."""

    __tablename__ = "closed_cycles"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # FK target renamed from cycles.id to payout_templates.id in #240 phase 3
    # (see that migration) -- the column/attribute name stays `cycle_id`
    # on purpose (minimal-touch: this whole subsystem is deleted wholesale
    # in #240 phase 4, not reworked).
    cycle_id: Mapped[int] = mapped_column(ForeignKey("payout_templates.id"), nullable=False)
    payout_day: Mapped[int] = mapped_column(nullable=False)
    closed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    income_amount: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    receiving_channel_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # A client-minted idempotency key, not a business concept -- see issue
    # #211's docstring on crud.close_cycle. NULL for any row created without
    # one (older rows, or a direct crud/API call that didn't pass request_id).
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Type reference only updated for #240 phase 3 (Cycle -> PayoutTemplate)
    # -- the `cycle` relationship name itself stays, same reasoning as
    # `cycle_id` above.
    cycle: Mapped["PayoutTemplate"] = relationship()


class ClosedCycleBalance(Base):
    """One channel's snapshotted activity within a ClosedCycle.
    channel_name/channel_color are denormalized (not a Channel FK) for the
    same reason as ClosedCycle.receiving_channel_name above. `net` is the
    channel's full running balance (as crud.channel_balances() computed it
    at closure time, including carry-in from prior cycles); `income`/
    `transfers_net`/`expenses_total` describe only this cycle's own
    activity and generally won't sum to `net` on their own -- both are
    useful, so both are kept rather than picking one."""

    __tablename__ = "closed_cycle_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    closed_cycle_id: Mapped[int] = mapped_column(ForeignKey("closed_cycles.id"), nullable=False)
    channel_name: Mapped[str] = mapped_column(String(100), nullable=False)
    channel_color: Mapped[str] = mapped_column(String(7), nullable=False)
    income: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    transfers_net: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    expenses_total: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    net: Mapped[float] = mapped_column(Numeric(10, 2), default=0)

    closed_cycle: Mapped[ClosedCycle] = relationship()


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
