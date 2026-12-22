import calendar
import json
import logging
import math
import secrets
import string
import zoneinfo
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, NamedTuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import models, schemas

logger = logging.getLogger("app.oauth")

# --- Channels ---------------------------------------------------------------

CHANNEL_TYPES: tuple[str, ...] = (
    "Traditional Bank",
    "Digital Bank",
    "E-Wallet",
    "Credit Card",
    "Time Deposit",
    "Payment Gateway",
    "Investment",
    "Cash",
)

# Quick-add presets for channels common in the Philippines. These are brand
# colors + initials rendered through the existing badge component, not actual
# logo artwork -- real logos are trademarked and can't be bundled here. A
# user can still upload their own image as a channel's logo.
_BANK = "Traditional Bank"
_DBANK = "Digital Bank"
_EWALLET = "E-Wallet"


def _preset(group: str, name: str, short: str, color: str, ptype: str) -> dict[str, str]:
    return {"group": group, "name": name, "short": short, "color": color, "type": ptype}


CHANNEL_PRESETS: tuple[dict[str, str], ...] = (
    _preset("Banks", "BDO", "BDO", "#003DA5", _BANK),
    _preset("Banks", "BPI", "BPI", "#C8102E", _BANK),
    _preset("Banks", "Metrobank", "MB", "#001B5E", _BANK),
    _preset("Banks", "Landbank", "LB", "#00693E", _BANK),
    _preset("Banks", "PNB", "PNB", "#7A1E1E", _BANK),
    _preset("Banks", "China Bank", "CB", "#004990", _BANK),
    _preset("Banks", "RCBC", "RCBC", "#0033A0", _BANK),
    _preset("Banks", "Security Bank", "SB", "#F47920", _BANK),
    _preset("Banks", "EastWest", "EW", "#ED1C24", _BANK),
    _preset("Banks", "UnionBank", "UB", "#F7941E", _BANK),
    _preset("Banks", "PSBank", "PS", "#FDB913", _BANK),
    _preset("Digital banks & e-wallets", "GCash", "GC", "#007DFE", _EWALLET),
    _preset("Digital banks & e-wallets", "Maya", "M", "#00D66F", _DBANK),
    _preset("Digital banks & e-wallets", "GrabPay", "GP", "#00B14F", _EWALLET),
    _preset("Digital banks & e-wallets", "ShopeePay", "SP", "#EE4D2D", _EWALLET),
    _preset("Digital banks & e-wallets", "Coins.ph", "CO", "#1E5AA8", _EWALLET),
    _preset("Digital banks & e-wallets", "SeaBank", "SB", "#EE7A0C", _DBANK),
    _preset("Digital banks & e-wallets", "Tonik", "TN", "#7A2EBE", _DBANK),
    _preset("Digital banks & e-wallets", "CIMB Bank PH", "CIMB", "#E4002B", _DBANK),
)


class ChannelInUseError(Exception):
    """Raised when deleting a channel that is still referenced elsewhere."""


class ExpenseCategoryInUseError(Exception):
    """Raised when deleting an expense category that's still tagged on an expense."""


class PayoutTemplateInUseError(Exception):
    """Raised when deleting a payout template that is still referenced elsewhere."""


class PayoutTemplateCapExceededError(Exception):
    """Raised when creating a payout template would exceed the user's
    configured User.payouts_per_month (see issue #191)."""


class PayoutTemplateDuplicatePayoutDayError(Exception):
    """Raised when creating/editing a payout template would leave two of the
    user's payout templates sharing the same payout_day -- see issue #212.
    Checked explicitly before the write so this surfaces as a normal
    validation error instead of the DB's own UniqueConstraint violation (an
    unhandled 500)."""


class OwnershipError(Exception):
    """Raised when a referenced row doesn't belong to the acting user."""


def _owned(db: Session, model: type[Any], id_: int, user_id: int | None) -> Any:
    return db.scalar(select(model).where(model.id == id_, model.user_id == user_id))


def _require_owned(
    db: Session, model: type[Any], id_: int | None, user_id: int | None, label: str
) -> None:
    if id_ is not None and _owned(db, model, id_, user_id) is None:
        raise OwnershipError(f"{label} not found.")


def _payout_id_for_payout_template(db: Session, payout_template_id: int) -> int:
    """The one real Payout row for this payout template -- 1:1 until a later
    phase of #240 introduces monthly generation. Internal-only translation so
    crud's external cycle_id-based API (OneTimeExpense/Transfer/
    GoalContribution/ChannelPlacement/GoalPlacement -- those schemas keep
    their "cycle_id" field name for now, see schemas.py) doesn't have to
    change yet. Callers are expected to have already validated the payout
    template's ownership (e.g. via `_require_owned`/`_owned` on
    `models.PayoutTemplate`) -- this does not re-check user_id itself."""
    payout_id = db.scalar(
        select(models.Payout.id).where(models.Payout.payout_template_id == payout_template_id)
    )
    if payout_id is None:
        raise OwnershipError("Payout template not found.")  # should be unreachable post-backfill
    return payout_id


def _delete_owned(db: Session, model: type[Any], id_: int, user_id: int | None) -> None:
    """Delete-if-owned for entities with no extra cleanup/validation on
    delete (contrast delete_channel/delete_payout_template's in-use checks or
    delete_goal's child cleanup, which stay bespoke)."""
    row = _owned(db, model, id_, user_id)
    if row is not None:
        db.delete(row)
        db.commit()


def _filter_by_name(items: list[Any], q: str | None) -> list[Any]:
    """In-Python name search for lists that can't be filtered at the query
    level because the same unfiltered result also feeds <select> dropdowns
    elsewhere on the same page (see expenses_page_data's channels/
    expense_categories) -- everywhere else, filtering happens via .ilike()
    in the list_*() query itself instead (e.g. list_expenses, see #216)."""
    if not q:
        return items
    needle = q.lower()
    return [item for item in items if needle in item.name.lower()]


# --- Users --------------------------------------------------------------------

# (code, label) pairs for the Account page's currency <select>.
CURRENCY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("PHP", "₱ PHP — Philippine Peso"),
    ("USD", "$ USD — US Dollar"),
    ("EUR", "€ EUR — Euro"),
    ("JPY", "¥ JPY — Japanese Yen"),
    ("GBP", "£ GBP — British Pound"),
    ("SGD", "$ SGD — Singapore Dollar"),
    ("AUD", "$ AUD — Australian Dollar"),
)
CURRENCY_CODES: frozenset[str] = frozenset(code for code, _ in CURRENCY_OPTIONS)
CURRENCY_SYMBOLS: dict[str, str] = {
    "PHP": "₱",
    "USD": "$",
    "EUR": "€",
    "JPY": "¥",
    "GBP": "£",
    "SGD": "$",
    "AUD": "$",
}
DEFAULT_CURRENCY_SYMBOL = CURRENCY_SYMBOLS["PHP"]


def currency_symbol_for(user: models.User | None) -> str:
    if user is None:
        return DEFAULT_CURRENCY_SYMBOL
    return CURRENCY_SYMBOLS.get(user.currency_code, DEFAULT_CURRENCY_SYMBOL)


TIMEZONE_OPTIONS: tuple[str, ...] = tuple(sorted(zoneinfo.available_timezones()))

# Named accent/gold/rust token sets a user can pick between on the Account
# page -- see issue #170. Distinct from light/dark mode: each palette works
# in both. "ledger" is the app's original/default look (matches input.css's
# base @theme values unmodified); the other three get their own [data-palette]
# override blocks there. accent/gold/rust here mirror each palette's *light*
# mode swatch colors, just for rendering the picker's preview dots -- the
# actual dark-mode variants only exist in input.css, not duplicated here.
PALETTE_OPTIONS: tuple[dict[str, str], ...] = (
    {"key": "ledger", "label": "Ledger", "accent": "#2f56e8", "gold": "#a5720f", "rust": "#c53d3d"},
    {"key": "slate", "label": "Slate", "accent": "#51677d", "gold": "#8a7a5c", "rust": "#93564f"},
    {"key": "forest", "label": "Forest", "accent": "#2f7d5a", "gold": "#8a7a2f", "rust": "#a34a3d"},
    {"key": "sunset", "label": "Sunset", "accent": "#d9683f", "gold": "#c98a2f", "rust": "#b23b55"},
)
PALETTE_KEYS: frozenset[str] = frozenset(p["key"] for p in PALETTE_OPTIONS)


def get_user(db: Session, user_id: int) -> models.User | None:
    return db.get(models.User, user_id)


def get_user_by_email(db: Session, email: str) -> models.User | None:
    # Case-insensitive: an OAuth provider's verified email casing isn't
    # guaranteed to match how the user (or an operator via manage_users.py)
    # originally typed it -- see issue #71.
    return db.scalar(select(models.User).where(models.User.email == email.strip().lower()))


def create_user(db: Session, email: str) -> models.User:
    user = models.User(email=email.strip().lower())
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_oauth_identity(
    db: Session, provider: str, provider_user_id: str
) -> models.OAuthIdentity | None:
    return db.scalar(
        select(models.OAuthIdentity).where(
            models.OAuthIdentity.provider == provider,
            models.OAuthIdentity.provider_user_id == provider_user_id,
        )
    )


def create_oauth_identity(
    db: Session, user: models.User, provider: str, provider_user_id: str, email: str
) -> models.OAuthIdentity:
    identity = models.OAuthIdentity(
        user_id=user.id, provider=provider, provider_user_id=provider_user_id, email=email
    )
    db.add(identity)
    db.commit()
    db.refresh(identity)
    return identity


OAuthLoginError = Literal["already_has_account", "no_account", "invalid_key", "terms_not_accepted"]


class OAuthLoginResult(NamedTuple):
    user: models.User | None
    error: OAuthLoginError | None


def resolve_oauth_login(
    db: Session,
    provider: str,
    provider_user_id: str,
    email: str,
    pending_invite_key: str,
    pending_intent: str,
    pending_terms_accepted: bool = False,
) -> OAuthLoginResult:
    """The account-linking decision tree for an OAuth callback: identity
    lookup -> email match -> auto-link -> invite-key validation -> account
    creation. Pulled out of app/routers/oauth.py (see issue #82) so the
    router can stay thin (parse -> call -> respond) like every other router
    in this app -- this was the one place business logic lived directly in
    a route handler."""
    identity = get_oauth_identity(db, provider, provider_user_id)
    if identity is not None:
        if pending_intent == "signup":
            return OAuthLoginResult(user=None, error="already_has_account")
        return OAuthLoginResult(user=identity.user, error=None)

    existing_user = get_user_by_email(db, email)
    if existing_user is not None:
        if pending_intent == "signup":
            return OAuthLoginResult(user=None, error="already_has_account")
        create_oauth_identity(db, existing_user, provider, provider_user_id, email)
        return OAuthLoginResult(user=existing_user, error=None)

    if not pending_invite_key:
        return OAuthLoginResult(user=None, error="no_account")

    signup_key = get_active_signup_key(db, pending_invite_key)
    if signup_key is None:
        return OAuthLoginResult(user=None, error="invalid_key")

    # Backstop against a tampered/direct request bypassing signup.html's
    # required checkbox -- see issue #171. Checked here, not earlier, so an
    # existing-email auto-link (never reaches this branch) and a login
    # attempt are both unaffected regardless of this flag's value.
    if not pending_terms_accepted:
        return OAuthLoginResult(user=None, error="terms_not_accepted")

    user = create_user(db, email)
    user.terms_accepted_at = datetime.now(UTC)
    db.commit()
    redeem_signup_key(db, signup_key)
    logger.info("New account created via signup key: %r", email)
    create_oauth_identity(db, user, provider, provider_user_id, email)
    return OAuthLoginResult(user=user, error=None)


def update_profile(
    db: Session,
    user: models.User,
    *,
    display_name: str | None,
    currency_code: str,
    timezone: str | None,
    notify_cash_flow_warnings: bool,
) -> None:
    user.display_name = display_name
    user.currency_code = currency_code
    user.timezone = timezone
    user.notify_cash_flow_warnings = notify_cash_flow_warnings
    db.commit()


def update_palette(db: Session, user: models.User, palette: str) -> None:
    user.palette = palette
    db.commit()


def update_payouts_per_month(db: Session, user: models.User, payouts_per_month: int) -> None:
    user.payouts_per_month = payouts_per_month
    db.commit()


def set_avatar(db: Session, user: models.User, data: bytes, mimetype: str) -> None:
    user.avatar_data = data
    user.avatar_mimetype = mimetype
    db.commit()


def clear_avatar(db: Session, user: models.User) -> None:
    user.avatar_data = None
    user.avatar_mimetype = None
    db.commit()


# --- Onboarding ---------------------------------------------------------------


def _has_any_expenses(db: Session, user_id: int) -> bool:
    stmt = select(models.Expense.id).where(models.Expense.user_id == user_id).limit(1)
    return db.scalar(stmt) is not None


def compute_onboarding_step(
    user: models.User,
    channels: list[models.Channel],
    payout_templates: list[models.PayoutTemplate],
    has_expenses: bool,
) -> int | None:
    """1/2/3 for the active onboarding step, or None once onboarding is
    finished (explicitly skipped, or all three prerequisites now exist --
    see create_expense()'s auto-complete). Never re-derived from data once
    finished, so e.g. later deleting a channel doesn't resurrect the banner."""
    if user.onboarding_completed_at is not None:
        return None
    if not channels:
        return 1
    if not payout_templates:
        return 2
    if not has_expenses:
        return 3
    return None


def needs_onboarding(db: Session, user: models.User) -> bool:
    if user.onboarding_completed_at is not None:
        return False
    channels = list_channels(db, user.id)
    if not channels:
        return True
    if not list_payout_templates(db, user.id):
        return True
    return not _has_any_expenses(db, user.id)


def _has_any_transfers(db: Session, user_id: int) -> bool:
    stmt = select(models.Transfer.id).where(models.Transfer.user_id == user_id).limit(1)
    return db.scalar(stmt) is not None


def needs_nudge(db: Session, user_id: int, section: str, is_empty: bool) -> bool:
    """Whether the first-visit nudge banner for `section` (one of "cashflow",
    "goals", "credit", "assets" -- see issue #138) should show. Only while
    the section is still empty *and* hasn't been explicitly dismissed --
    auto-clears the moment either flips, same "auto-completes on real data"
    spirit as the Channels/Recurring payouts/Expenses flow above, just
    per-section instead of a single global timestamp."""
    if not is_empty:
        return False
    stmt = (
        select(models.OnboardingNudge.id)
        .where(models.OnboardingNudge.user_id == user_id, models.OnboardingNudge.section == section)
        .limit(1)
    )
    return db.scalar(stmt) is None


def dismiss_nudge(db: Session, user_id: int, section: str) -> None:
    existing = db.scalar(
        select(models.OnboardingNudge).where(
            models.OnboardingNudge.user_id == user_id, models.OnboardingNudge.section == section
        )
    )
    if existing is None:
        db.add(models.OnboardingNudge(user_id=user_id, section=section))
        db.commit()


def skip_onboarding(db: Session, user: models.User) -> None:
    user.onboarding_completed_at = datetime.now(UTC)
    db.commit()


# --- Signup keys --------------------------------------------------------------

# The key is never hand-typed anymore -- it's only ever passed via the
# /signup?invite_key=... link the operator sends -- so there's no need to
# exclude visually-ambiguous characters the way a hand-typed code would.
_SIGNUP_KEY_ALPHABET = string.ascii_letters + string.digits
_SIGNUP_KEY_LENGTH = 15


def generate_signup_key_value() -> str:
    return "".join(secrets.choice(_SIGNUP_KEY_ALPHABET) for _ in range(_SIGNUP_KEY_LENGTH))


def create_signup_key(
    db: Session, max_uses: int = 1, expires_at: datetime | None = None
) -> models.SignupKey:
    key = models.SignupKey(
        key=generate_signup_key_value(), max_uses=max_uses, expires_at=expires_at
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return key


def get_active_signup_key(db: Session, key_value: str) -> models.SignupKey | None:
    key = db.scalar(select(models.SignupKey).where(models.SignupKey.key == key_value))
    if key is None or key.use_count >= key.max_uses:
        return None
    expires_at = key.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            # SQLite (used in tests) doesn't persist tzinfo on DateTime(timezone=True) columns.
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            return None
    return key


def redeem_signup_key(db: Session, key: models.SignupKey) -> None:
    key.use_count += 1
    db.commit()


# --- Channels ---------------------------------------------------------------


def list_channels(db: Session, user_id: int | None) -> list[models.Channel]:
    stmt = select(models.Channel).where(models.Channel.user_id == user_id)
    return list(db.scalars(stmt.order_by(models.Channel.name)))


def create_channel(db: Session, data: schemas.ChannelCreate, user_id: int | None) -> models.Channel:
    channel = models.Channel(
        name=data.name,
        color=data.color,
        channel_type=data.channel_type,
        badge_label=data.badge_label,
        user_id=user_id,
    )
    db.add(channel)
    db.commit()
    db.refresh(channel)
    return channel


def update_channel(
    db: Session, channel_id: int, data: schemas.ChannelUpdate, user_id: int
) -> models.Channel | None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is not None:
        channel.name = data.name
        channel.color = data.color
        channel.channel_type = data.channel_type
        channel.current_amount = data.current_amount
        db.commit()
        db.refresh(channel)
    return channel


def get_channel_logo(db: Session, channel_id: int, user_id: int) -> models.Channel | None:
    return _owned(db, models.Channel, channel_id, user_id)


def set_channel_logo(
    db: Session, channel_id: int, data: bytes, mimetype: str, user_id: int
) -> models.Channel | None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is not None:
        channel.logo_data = data
        channel.logo_mimetype = mimetype
        db.commit()
    return channel


def clear_channel_logo(db: Session, channel_id: int, user_id: int) -> models.Channel | None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is not None:
        channel.logo_data = None
        channel.logo_mimetype = None
        db.commit()
    return channel


def _channel_placements_for_payout(
    db: Session, payout_id: int, user_id: int
) -> list[models.ChannelPlacement]:
    stmt = select(models.ChannelPlacement).where(
        models.ChannelPlacement.payout_id == payout_id,
        models.ChannelPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_channel_placements(
    db: Session, payout_template_id: int, user_id: int
) -> list[models.ChannelPlacement]:
    return _channel_placements_for_payout(
        db, _payout_id_for_payout_template(db, payout_template_id), user_id
    )


def place_channel(
    db: Session, payout_template_id: int, channel_id: int, x: float, y: float, user_id: int
) -> models.ChannelPlacement:
    _require_owned(db, models.PayoutTemplate, payout_template_id, user_id, "Payout template")
    _require_owned(db, models.Channel, channel_id, user_id, "Channel")
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    placement = db.scalar(
        select(models.ChannelPlacement).where(
            models.ChannelPlacement.payout_id == payout_id,
            models.ChannelPlacement.channel_id == channel_id,
            models.ChannelPlacement.user_id == user_id,
        )
    )
    if placement is None:
        placement = models.ChannelPlacement(
            payout_id=payout_id, channel_id=channel_id, x=x, y=y, user_id=user_id
        )
        db.add(placement)
    else:
        placement.x = x
        placement.y = y
    db.commit()
    db.refresh(placement)
    return placement


def remove_channel_placement(
    db: Session, payout_template_id: int, channel_id: int, user_id: int
) -> None:
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    placement = db.scalar(
        select(models.ChannelPlacement).where(
            models.ChannelPlacement.payout_id == payout_id,
            models.ChannelPlacement.channel_id == channel_id,
            models.ChannelPlacement.user_id == user_id,
        )
    )
    if placement is not None:
        db.delete(placement)
        db.commit()


def delete_channel(db: Session, channel_id: int, user_id: int) -> None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is None:
        return

    in_use = (
        db.query(models.PayoutTemplate)
        .filter_by(receiving_channel_id=channel_id, user_id=user_id)
        .first()
        or db.query(models.Expense).filter_by(channel_id=channel_id, user_id=user_id).first()
        or db.query(models.OneTimeExpense).filter_by(channel_id=channel_id, user_id=user_id).first()
        or db.query(models.Transfer)
        .filter(
            models.Transfer.user_id == user_id,
            or_(
                models.Transfer.from_channel_id == channel_id,
                models.Transfer.to_channel_id == channel_id,
            ),
        )
        .first()
        or db.query(models.GoalContribution)
        .filter_by(channel_id=channel_id, user_id=user_id)
        .first()
        or db.query(models.Goal).filter_by(channel_id=channel_id, user_id=user_id).first()
        or db.query(models.CreditLine).filter_by(channel_id=channel_id, user_id=user_id).first()
        or db.query(models.Asset).filter_by(channel_id=channel_id, user_id=user_id).first()
    )
    if in_use is not None:
        raise ChannelInUseError(
            "This channel is still used by a payout template, expense, "
            "one-time expense, transfer, goal contribution, goal, credit "
            "line, or asset, and can't be deleted until those are removed "
            "or reassigned."
        )

    db.query(models.ChannelPlacement).filter_by(channel_id=channel_id, user_id=user_id).delete()
    db.delete(channel)
    db.commit()


# --- Payout templates --------------------------------------------------


def list_payout_templates(db: Session, user_id: int | None) -> list[models.PayoutTemplate]:
    stmt = (
        select(models.PayoutTemplate)
        .where(models.PayoutTemplate.user_id == user_id)
        .order_by(models.PayoutTemplate.payout_day, models.PayoutTemplate.id)
    )
    return list(db.scalars(stmt))


def ordinal_label(day: int) -> str:
    """1 -> "1st", 2 -> "2nd", 3 -> "3rd", 11/12/13 -> "11th"/"12th"/"13th",
    else "Nth" -- the sole display form for a payout template now that the
    free-text `label` field is gone (see issue #189)."""
    suffix = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def _require_unique_payout_day(
    db: Session, user_id: int | None, payout_day: int, exclude_payout_template_id: int | None
) -> None:
    stmt = select(models.PayoutTemplate.id).where(
        models.PayoutTemplate.user_id == user_id, models.PayoutTemplate.payout_day == payout_day
    )
    if exclude_payout_template_id is not None:
        stmt = stmt.where(models.PayoutTemplate.id != exclude_payout_template_id)
    if db.scalar(stmt) is not None:
        raise PayoutTemplateDuplicatePayoutDayError(
            f"You already have a payout template on the {ordinal_label(payout_day)} -- "
            "each payout template needs its own day."
        )


def create_payout_template(
    db: Session, data: schemas.PayoutTemplateCreate, user_id: int | None
) -> models.PayoutTemplate:
    _require_owned(db, models.Channel, data.receiving_channel_id, user_id, "Receiving channel")
    _require_unique_payout_day(db, user_id, data.payout_day, exclude_payout_template_id=None)
    # Orphaned rows (user_id=None, e.g. app/seed.py) aren't capped -- there's
    # no User row to read a limit from, and seeding isn't a real user flow.
    #
    # This check-then-insert has a benign TOCTOU race (see issue #212): two
    # near-simultaneous requests can both read the same pre-insert count and
    # both pass, landing one payout template over payouts_per_month. Not
    # backed by a DB constraint (unlike payout_day's uniqueness above) since
    # the cap is a soft, user-adjustable preference rather than a real
    # invariant -- the worst case is a harmless one-template overshoot the
    # user can immediately see and fix, not corrupted data, so a full fix
    # (locking read, or a DB-level check) isn't worth the complexity here.
    if user_id is not None:
        user = get_user(db, user_id)
        payouts_per_month = user.payouts_per_month if user is not None else 1
        if len(list_payout_templates(db, user_id)) >= payouts_per_month:
            raise PayoutTemplateCapExceededError(
                f"You've configured {payouts_per_month} payout"
                f"{'s' if payouts_per_month != 1 else ''} per month. "
                "Raise the count before adding another."
            )
    payout_template = models.PayoutTemplate(
        income_amount=data.income_amount,
        receiving_channel_id=data.receiving_channel_id,
        payout_day=data.payout_day,
        user_id=user_id,
    )
    db.add(payout_template)
    db.commit()
    db.refresh(payout_template)
    # #240 phase 2 repoints OneTimeExpense/Transfer/GoalContribution/
    # ChannelPlacement/GoalPlacement onto Payout rather than PayoutTemplate
    # directly, and _payout_id_for_payout_template assumes exactly one
    # Payout row per PayoutTemplate (the same invariant the migration's
    # one-per-existing-template backfill establishes) -- so a newly created
    # PayoutTemplate needs its own paired Payout row for that assumption to
    # keep holding. Payout's own income_amount/receiving_channel_id/date
    # aren't read by any balance calculation yet (those still read straight
    # off PayoutTemplate) -- this row exists only to be a stable FK target
    # until a later phase of #240 gives Payout rows their own independent
    # lifecycle.
    db.add(
        models.Payout(
            user_id=user_id,
            payout_template_id=payout_template.id,
            date=_most_recent_monthly_occurrence(data.payout_day, datetime.now(UTC).date()),
            income_amount=data.income_amount,
            receiving_channel_id=data.receiving_channel_id,
        )
    )
    db.commit()
    return payout_template


def update_payout_template(
    db: Session, payout_template_id: int, data: schemas.PayoutTemplateUpdate, user_id: int
) -> models.PayoutTemplate | None:
    _require_owned(db, models.Channel, data.receiving_channel_id, user_id, "Receiving channel")
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    if payout_template is not None:
        _require_unique_payout_day(
            db, user_id, data.payout_day, exclude_payout_template_id=payout_template_id
        )
        payout_template.income_amount = data.income_amount
        payout_template.receiving_channel_id = data.receiving_channel_id
        payout_template.payout_day = data.payout_day
        db.commit()
        db.refresh(payout_template)
    return payout_template


def delete_payout_template(db: Session, payout_template_id: int, user_id: int) -> None:
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    if payout_template is None:
        return

    # Checked separately from the "still in use" case below: closing a cycle
    # is deliberately permanent (see ClosedCycle's docstring) -- there's no
    # route that deletes a ClosedCycle -- so a payout template with any
    # closed-cycle history can never become deletable, not just "not yet".
    # Without this check, deleting one hits an unhandled IntegrityError
    # instead, since ClosedCycle.cycle_id is a NOT NULL FK with no cascade.
    if db.query(models.ClosedCycle).filter_by(cycle_id=payout_template_id, user_id=user_id).first():
        raise PayoutTemplateInUseError(
            "This payout template has closed-cycle history and can't be "
            "deleted -- closing a cycle is permanent."
        )

    # OneTimeExpense/Transfer/GoalContribution/ChannelPlacement/GoalPlacement
    # are keyed by payout_id now (#240 phase 2) -- create_payout_template
    # pairs every PayoutTemplate with exactly one Payout row (mirroring the
    # migration's backfill), so _payout_id_for_payout_template is safe to
    # call unconditionally here.
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    # Expense no longer ties to one PayoutTemplate (#240 phase 4), so it's
    # no longer part of this in-use check -- a recurring expense never
    # blocks a payout template from being deleted now.
    in_use = (
        db.query(models.OneTimeExpense).filter_by(payout_id=payout_id, user_id=user_id).first()
        or db.query(models.Transfer).filter_by(payout_id=payout_id, user_id=user_id).first()
        or db.query(models.GoalContribution).filter_by(payout_id=payout_id, user_id=user_id).first()
        or db.query(models.ChannelPlacement).filter_by(payout_id=payout_id, user_id=user_id).first()
        or db.query(models.GoalPlacement).filter_by(payout_id=payout_id, user_id=user_id).first()
    )
    if in_use is not None:
        raise PayoutTemplateInUseError(
            "This payout template is still used by a one-time expense, "
            "transfer, goal contribution, or canvas placement, and can't be "
            "deleted until those are removed or reassigned."
        )

    # The template's paired Payout row (see create_payout_template) has no
    # cascade on its own payout_template_id FK, so it must go before the
    # PayoutTemplate itself or this hits an unhandled IntegrityError.
    db.query(models.Payout).filter_by(
        payout_template_id=payout_template_id, user_id=user_id
    ).delete()
    db.delete(payout_template)
    db.commit()


# --- Expense categories ---------------------------------------------------------


def list_expense_categories(db: Session, user_id: int | None) -> list[models.ExpenseCategory]:
    stmt = select(models.ExpenseCategory).where(models.ExpenseCategory.user_id == user_id)
    return list(db.scalars(stmt.order_by(models.ExpenseCategory.name)))


def create_expense_category(
    db: Session, data: schemas.ExpenseCategoryCreate, user_id: int | None
) -> models.ExpenseCategory:
    category = models.ExpenseCategory(name=data.name, color=data.color, user_id=user_id)
    db.add(category)
    db.commit()
    db.refresh(category)
    return category


def update_expense_category(
    db: Session, category_id: int, data: schemas.ExpenseCategoryUpdate, user_id: int
) -> models.ExpenseCategory | None:
    category = _owned(db, models.ExpenseCategory, category_id, user_id)
    if category is not None:
        category.name = data.name
        category.color = data.color
        db.commit()
        db.refresh(category)
    return category


def delete_expense_category(db: Session, category_id: int, user_id: int) -> None:
    category = _owned(db, models.ExpenseCategory, category_id, user_id)
    if category is None:
        return

    in_use = (
        db.query(models.Expense).filter_by(category_id=category_id, user_id=user_id).first()
        or db.query(models.OneTimeExpense)
        .filter_by(category_id=category_id, user_id=user_id)
        .first()
    )
    if in_use is not None:
        raise ExpenseCategoryInUseError(
            "This category is still used by an expense, and can't be deleted "
            "until those are removed or reassigned."
        )

    db.delete(category)
    db.commit()


# --- Expenses -----------------------------------------------------------------


def list_expenses(db: Session, user_id: int, q: str | None = None) -> list[models.Expense]:
    stmt = (
        select(models.Expense).where(models.Expense.user_id == user_id).order_by(models.Expense.id)
    )
    if q:
        stmt = stmt.where(models.Expense.name.ilike(f"%{q}%"))
    return list(db.scalars(stmt))


def create_expense(db: Session, data: schemas.ExpenseCreate, user_id: int | None) -> models.Expense:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    expense = models.Expense(**data.model_dump(), user_id=user_id)
    db.add(expense)
    # This expense is necessarily the user's first once onboarding_completed_at
    # is still unset (steps 1/2 already require a channel + payout template
    # to exist), so adding it is exactly the "all three prerequisites now
    # exist" completion condition -- see compute_onboarding_step().
    user = get_user(db, user_id) if user_id is not None else None
    if user is not None and user.onboarding_completed_at is None:
        user.onboarding_completed_at = datetime.now(UTC)
    db.commit()
    db.refresh(expense)
    return expense


def update_expense(
    db: Session, expense_id: int, data: schemas.ExpenseUpdate, user_id: int
) -> models.Expense | None:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is not None:
        expense.name = data.name
        expense.amount = data.amount
        expense.channel_id = data.channel_id
        expense.category_id = data.category_id
        expense.due_day = data.due_day
        db.commit()
        db.refresh(expense)
    return expense


def delete_expense(db: Session, expense_id: int, user_id: int) -> None:
    _delete_owned(db, models.Expense, expense_id, user_id)


def set_expense_paid(db: Session, expense_id: int, user_id: int, paid: bool) -> None:
    """A simple manual paid/unpaid marker -- see Expense.paid's docstring
    for why this doesn't auto-reset per payout cycle (issue #85)."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    expense.paid = paid
    db.commit()


def set_expense_active(db: Session, expense_id: int, user_id: int, active: bool) -> None:
    """Pause/resume a recurring expense without deleting it -- see
    Expense.active's docstring (issue #86)."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    expense.active = active
    db.commit()


# --- One-time expenses ----------------------------------------------------------


def list_one_time_expenses(
    db: Session, user_id: int, q: str | None = None
) -> list[models.OneTimeExpense]:
    stmt = (
        select(models.OneTimeExpense)
        .where(models.OneTimeExpense.user_id == user_id)
        .order_by(models.OneTimeExpense.date.desc(), models.OneTimeExpense.id.desc())
    )
    if q:
        stmt = stmt.where(models.OneTimeExpense.name.ilike(f"%{q}%"))
    return list(db.scalars(stmt))


def create_one_time_expense(
    db: Session, data: schemas.OneTimeExpenseCreate, user_id: int | None
) -> models.OneTimeExpense:
    _require_owned(db, models.PayoutTemplate, data.cycle_id, user_id, "Payout template")
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    # data.model_dump() still carries the external "cycle_id" key (the
    # schema field is unchanged, see CLAUDE.md/#240 phase 2 notes) -- pop it
    # and resolve the model's real payout_id column instead.
    payload = data.model_dump()
    cycle_id = payload.pop("cycle_id")
    expense = models.OneTimeExpense(
        **payload, payout_id=_payout_id_for_payout_template(db, cycle_id), user_id=user_id
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense


def update_one_time_expense(
    db: Session, expense_id: int, data: schemas.OneTimeExpenseUpdate, user_id: int
) -> models.OneTimeExpense | None:
    _require_owned(db, models.PayoutTemplate, data.cycle_id, user_id, "Payout template")
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    expense = _owned(db, models.OneTimeExpense, expense_id, user_id)
    if expense is not None:
        expense.name = data.name
        expense.amount = data.amount
        expense.payout_id = _payout_id_for_payout_template(db, data.cycle_id)
        expense.channel_id = data.channel_id
        expense.category_id = data.category_id
        expense.date = data.date
        db.commit()
        db.refresh(expense)
    return expense


def delete_one_time_expense(db: Session, expense_id: int, user_id: int) -> None:
    _delete_owned(db, models.OneTimeExpense, expense_id, user_id)


def clear_one_time_expenses(db: Session, user_id: int) -> None:
    """Wipes every one-time expense the user has -- the Expenses page's
    "Clear all" action. Deliberately unconditional (no per-row selection):
    the expected flow is log-as-you-go, then clear once they're all
    accounted for elsewhere, same explicit/all-or-nothing shape as the rest
    of this app's mutations."""
    db.query(models.OneTimeExpense).filter_by(user_id=user_id).delete()
    db.commit()


def get_one_time_expense_receipt(
    db: Session, expense_id: int, user_id: int
) -> models.OneTimeExpense | None:
    return _owned(db, models.OneTimeExpense, expense_id, user_id)


def set_one_time_expense_receipt(
    db: Session, expense_id: int, data: bytes, mimetype: str, user_id: int
) -> models.OneTimeExpense | None:
    expense = _owned(db, models.OneTimeExpense, expense_id, user_id)
    if expense is not None:
        expense.receipt_data = data
        expense.receipt_mimetype = mimetype
        db.commit()
    return expense


def clear_one_time_expense_receipt(
    db: Session, expense_id: int, user_id: int
) -> models.OneTimeExpense | None:
    expense = _owned(db, models.OneTimeExpense, expense_id, user_id)
    if expense is not None:
        expense.receipt_data = None
        expense.receipt_mimetype = None
        db.commit()
    return expense


# --- Transfers ------------------------------------------------------------------


def _transfers_for_payout(db: Session, payout_id: int, user_id: int) -> list[models.Transfer]:
    stmt = (
        select(models.Transfer)
        .where(
            models.Transfer.payout_id == payout_id,
            models.Transfer.user_id == user_id,
        )
        .order_by(models.Transfer.id)
    )
    return list(db.scalars(stmt))


def list_transfers(db: Session, payout_template_id: int, user_id: int) -> list[models.Transfer]:
    return _transfers_for_payout(
        db, _payout_id_for_payout_template(db, payout_template_id), user_id
    )


def list_all_transfers(db: Session, user_id: int) -> list[models.Transfer]:
    stmt = (
        select(models.Transfer)
        .where(models.Transfer.user_id == user_id)
        .order_by(models.Transfer.payout_id, models.Transfer.id)
    )
    return list(db.scalars(stmt))


def create_transfer(db: Session, data: schemas.TransferCreate, user_id: int) -> models.Transfer:
    _require_owned(db, models.PayoutTemplate, data.cycle_id, user_id, "Payout template")
    _require_owned(db, models.Channel, data.from_channel_id, user_id, "From channel")
    _require_owned(db, models.Channel, data.to_channel_id, user_id, "To channel")
    payload = data.model_dump()
    payout_template_id = payload.pop("cycle_id")
    transfer = models.Transfer(
        **payload,
        payout_id=_payout_id_for_payout_template(db, payout_template_id),
        user_id=user_id,
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)
    return transfer


def update_transfer(
    db: Session, transfer_id: int, data: schemas.TransferUpdate, user_id: int
) -> models.Transfer | None:
    transfer = _owned(db, models.Transfer, transfer_id, user_id)
    if transfer is not None:
        transfer.amount = data.amount
        db.commit()
        db.refresh(transfer)
    return transfer


def delete_transfer(db: Session, transfer_id: int, user_id: int) -> None:
    _delete_owned(db, models.Transfer, transfer_id, user_id)


# --- Goal contributions -------------------------------------------------------


def _goal_contributions_for_payout(
    db: Session, payout_id: int, user_id: int | None
) -> list[models.GoalContribution]:
    stmt = select(models.GoalContribution).where(
        models.GoalContribution.payout_id == payout_id,
        models.GoalContribution.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_goal_contributions(
    db: Session, payout_template_id: int, user_id: int | None
) -> list[models.GoalContribution]:
    return _goal_contributions_for_payout(
        db, _payout_id_for_payout_template(db, payout_template_id), user_id
    )


def _recompute_goal_allocated(db: Session, goal_id: int, user_id: int | None) -> None:
    total = (
        db.scalar(
            select(func.sum(models.GoalContribution.amount)).where(
                models.GoalContribution.goal_id == goal_id,
                models.GoalContribution.user_id == user_id,
            )
        )
        or 0
    )
    goal = _owned(db, models.Goal, goal_id, user_id)
    if goal is not None:
        goal.allocated = goal.starting_allocated + total
        db.commit()


def create_goal_contribution(
    db: Session, data: schemas.GoalContributionCreate, user_id: int
) -> models.GoalContribution:
    _require_owned(db, models.Goal, data.goal_id, user_id, "Goal")
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.PayoutTemplate, data.cycle_id, user_id, "Payout template")
    payload = data.model_dump()
    payout_template_id = payload.pop("cycle_id")
    contribution = models.GoalContribution(
        **payload,
        payout_id=_payout_id_for_payout_template(db, payout_template_id),
        user_id=user_id,
    )
    db.add(contribution)
    db.commit()
    db.refresh(contribution)
    _recompute_goal_allocated(db, data.goal_id, user_id)
    return contribution


def update_goal_contribution(
    db: Session, contribution_id: int, data: schemas.GoalContributionUpdate, user_id: int
) -> models.GoalContribution | None:
    contribution = _owned(db, models.GoalContribution, contribution_id, user_id)
    if contribution is not None:
        contribution.amount = data.amount
        db.commit()
        db.refresh(contribution)
        _recompute_goal_allocated(db, contribution.goal_id, user_id)
    return contribution


def delete_goal_contribution(db: Session, contribution_id: int, user_id: int) -> None:
    contribution = _owned(db, models.GoalContribution, contribution_id, user_id)
    if contribution is not None:
        goal_id = contribution.goal_id
        db.delete(contribution)
        db.commit()
        _recompute_goal_allocated(db, goal_id, user_id)


_LAYOUT_COLUMN_WIDTH = 320.0
_LAYOUT_ROW_HEIGHT = 180.0
_LAYOUT_MARGIN = 36.0


def _layered_canvas_positions(
    channel_ids: list[int],
    goal_ids: list[int],
    transfers: list[schemas.CanvasTransferIn],
    goal_contributions: list[schemas.CanvasGoalContributionIn],
) -> tuple[dict[int, tuple[float, float]], dict[int, tuple[float, float]]]:
    """Arrange placed nodes into neat left-to-right columns by money-flow depth:
    channels with no incoming transfer start at column 0, and each node sits one
    column past its furthest predecessor, with goals trailing their funding
    channel. Any cycle (a transfer loop between channels) is broken by treating
    the second-visited node as depth 0 for that path, rather than recursing
    forever. Within each column, nodes are ordered by a barycenter heuristic
    (average position of their connected neighbors in the adjacent column) so
    edges routed straight across columns don't needlessly cross one another --
    exact crossing-free layout isn't always possible, but this avoids the
    avoidable cases."""
    NodeKey = tuple[str, int]
    nodes: set[NodeKey] = {("channel", c) for c in channel_ids} | {("goal", g) for g in goal_ids}

    incoming: dict[NodeKey, list[NodeKey]] = {node: [] for node in nodes}
    outgoing: dict[NodeKey, list[NodeKey]] = {node: [] for node in nodes}
    for transfer in transfers:
        src, dst = ("channel", transfer.from_channel_id), ("channel", transfer.to_channel_id)
        if src in incoming and dst in incoming:
            incoming[dst].append(src)
            outgoing[src].append(dst)
    for contribution in goal_contributions:
        src, dst = ("channel", contribution.channel_id), ("goal", contribution.goal_id)
        if src in incoming and dst in incoming:
            incoming[dst].append(src)
            outgoing[src].append(dst)

    depth: dict[NodeKey, int] = {}

    def resolve(node: NodeKey, path: frozenset[NodeKey]) -> int:
        if node in depth:
            return depth[node]
        if node in path:
            return 0
        preds = incoming[node]
        result = 0 if not preds else 1 + max(resolve(p, path | {node}) for p in preds)
        depth[node] = result
        return result

    for node in sorted(nodes):
        resolve(node, frozenset())

    columns: dict[int, list[NodeKey]] = {}
    for node, col in depth.items():
        columns.setdefault(col, []).append(node)
    for col in columns:
        columns[col].sort()

    def barycenter(
        node: NodeKey,
        linked_nodes: list[NodeKey],
        ref_index: dict[NodeKey, int],
        fallback: dict[NodeKey, int],
    ) -> float:
        linked = [n for n in linked_nodes if n in ref_index]
        if not linked:
            return float(fallback[node])
        return sum(ref_index[n] for n in linked) / len(linked)

    def reorder_pass(
        col_order: list[int], neighbors: dict[NodeKey, list[NodeKey]], reference_offset: int
    ) -> None:
        for col in col_order:
            ref_col = col + reference_offset
            if ref_col not in columns:
                continue
            ref_index = {node: i for i, node in enumerate(columns[ref_col])}
            fallback = {node: i for i, node in enumerate(columns[col])}
            columns[col] = sorted(
                columns[col],
                key=lambda n: (barycenter(n, neighbors[n], ref_index, fallback), n),
            )

    ascending = sorted(columns)
    for _ in range(2):
        reorder_pass(ascending, incoming, -1)
        reorder_pass(list(reversed(ascending)), outgoing, 1)

    channel_positions: dict[int, tuple[float, float]] = {}
    goal_positions: dict[int, tuple[float, float]] = {}
    for col in sorted(columns):
        x = _LAYOUT_MARGIN + col * _LAYOUT_COLUMN_WIDTH
        for row, (kind, node_id) in enumerate(columns[col]):
            y = _LAYOUT_MARGIN + row * _LAYOUT_ROW_HEIGHT
            if kind == "channel":
                channel_positions[node_id] = (x, y)
            else:
                goal_positions[node_id] = (x, y)
    return channel_positions, goal_positions


def save_canvas(
    db: Session, payout_template_id: int, data: schemas.CanvasSaveIn, user_id: int | None
) -> str | None:
    """Replace a payout template's placements/transfers/goal contributions to
    match a client's staged canvas edits, in one transaction. Returns an
    error message (making no changes) if any placed node has no connection,
    else None."""
    _require_owned(db, models.PayoutTemplate, payout_template_id, user_id, "Payout template")
    for channel_placement in data.channel_placements:
        _require_owned(db, models.Channel, channel_placement.channel_id, user_id, "Channel")
    for goal_placement in data.goal_placements:
        _require_owned(db, models.Goal, goal_placement.goal_id, user_id, "Goal")
    for transfer in data.transfers:
        _require_owned(db, models.Channel, transfer.from_channel_id, user_id, "From channel")
        _require_owned(db, models.Channel, transfer.to_channel_id, user_id, "To channel")
    for contribution in data.goal_contributions:
        _require_owned(db, models.Channel, contribution.channel_id, user_id, "Channel")
        _require_owned(db, models.Goal, contribution.goal_id, user_id, "Goal")

    placed_channel_ids = {p.channel_id for p in data.channel_placements}
    placed_goal_ids = {p.goal_id for p in data.goal_placements}
    connected_channel_ids = (
        {t.from_channel_id for t in data.transfers}
        | {t.to_channel_id for t in data.transfers}
        | {c.channel_id for c in data.goal_contributions}
    )
    connected_goal_ids = {c.goal_id for c in data.goal_contributions}

    if (placed_channel_ids - connected_channel_ids) or (placed_goal_ids - connected_goal_ids):
        return "Every node on the canvas needs at least one connection before saving."

    # Resolved once and reused for every reference below, rather than once
    # per query/insert, to avoid N+1 lookups against payouts (#240 phase 2).
    payout_id = _payout_id_for_payout_template(db, payout_template_id)

    affected_goal_ids = {
        c.goal_id for c in list_goal_contributions(db, payout_template_id, user_id)
    } | connected_goal_ids

    channel_positions, goal_positions = _layered_canvas_positions(
        sorted(placed_channel_ids), sorted(placed_goal_ids), data.transfers, data.goal_contributions
    )

    db.query(models.ChannelPlacement).filter_by(payout_id=payout_id, user_id=user_id).delete()
    db.query(models.GoalPlacement).filter_by(payout_id=payout_id, user_id=user_id).delete()
    db.query(models.Transfer).filter_by(payout_id=payout_id, user_id=user_id).delete()
    db.query(models.GoalContribution).filter_by(payout_id=payout_id, user_id=user_id).delete()

    for channel_placement in data.channel_placements:
        x, y = channel_positions[channel_placement.channel_id]
        db.add(
            models.ChannelPlacement(
                payout_id=payout_id,
                channel_id=channel_placement.channel_id,
                x=x,
                y=y,
                user_id=user_id,
            )
        )
    for goal_placement in data.goal_placements:
        x, y = goal_positions[goal_placement.goal_id]
        db.add(
            models.GoalPlacement(
                payout_id=payout_id,
                goal_id=goal_placement.goal_id,
                x=x,
                y=y,
                user_id=user_id,
            )
        )
    for transfer in data.transfers:
        db.add(
            models.Transfer(
                payout_id=payout_id,
                from_channel_id=transfer.from_channel_id,
                to_channel_id=transfer.to_channel_id,
                amount=transfer.amount,
                user_id=user_id,
            )
        )
    for contribution in data.goal_contributions:
        db.add(
            models.GoalContribution(
                payout_id=payout_id,
                channel_id=contribution.channel_id,
                goal_id=contribution.goal_id,
                amount=contribution.amount,
                user_id=user_id,
            )
        )
    db.commit()

    for goal_id in affected_goal_ids:
        _recompute_goal_allocated(db, goal_id, user_id)

    return None


def preview_canvas(
    db: Session, payout_template_id: int, data: schemas.CanvasSaveIn, user_id: int
) -> schemas.CanvasPreviewOut:
    """Compute channel balances and goal-contribution totals as if `data`'s
    transfers/goal contributions were this payout template's saved state,
    without writing anything to the database. Everything else that feeds a
    balance -- expenses, this template's income, and carry-in from prior
    (already saved) payout templates -- is real, persisted data, since none
    of that is affected by edits still staged on this template's canvas."""
    _require_owned(db, models.PayoutTemplate, payout_template_id, user_id, "Payout template")
    for transfer in data.transfers:
        _require_owned(db, models.Channel, transfer.from_channel_id, user_id, "From channel")
        _require_owned(db, models.Channel, transfer.to_channel_id, user_id, "To channel")
    for contribution in data.goal_contributions:
        _require_owned(db, models.Channel, contribution.channel_id, user_id, "Channel")
        _require_owned(db, models.Goal, contribution.goal_id, user_id, "Goal")

    carry_in = _carry_in_for_payout_template(db, payout_template_id, user_id)
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    channels = list_channels(db, user_id)
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    # Recurring Expense no longer ties to one PayoutTemplate (#240 phase 4)
    # and `carry_in` above already has every active one subtracted exactly
    # once (see _all_channel_balances) -- re-applying them here would double
    # -count. Only this payout's own one-time expenses need adding on top.
    expenses: list[models.OneTimeExpense] = [
        e for e in list_one_time_expenses(db, user_id) if e.payout_id == payout_id
    ]

    channel_balances_out: dict[int, float] = {}
    for channel in channels:
        net = carry_in.get(channel.id, 0.0)
        if payout_template is not None and payout_template.receiving_channel_id == channel.id:
            net += float(payout_template.income_amount)
        net += sum(t.amount for t in data.transfers if t.to_channel_id == channel.id)
        net -= sum(t.amount for t in data.transfers if t.from_channel_id == channel.id)
        net -= sum(float(e.amount) for e in expenses if e.channel_id == channel.id)
        net -= sum(c.amount for c in data.goal_contributions if c.channel_id == channel.id)
        channel_balances_out[channel.id] = net

    goal_contributed: dict[int, float] = {}
    for contribution in data.goal_contributions:
        goal_contributed[contribution.goal_id] = (
            goal_contributed.get(contribution.goal_id, 0.0) + contribution.amount
        )

    payout_template_count = len(list_payout_templates(db, user_id))
    underfunded_goal_ids = [
        goal.id
        for goal in list_goals(db, user_id)
        if goal_contributed.get(goal.id, 0.0) < goal_payout_amount(goal, payout_template_count)
    ]
    unfunded_channel_ids = [
        channel_id for channel_id, net in channel_balances_out.items() if net < 0
    ]

    return schemas.CanvasPreviewOut(
        channel_balances=channel_balances_out,
        goal_contributed=goal_contributed,
        unfunded_channel_ids=unfunded_channel_ids,
        underfunded_goal_ids=underfunded_goal_ids,
    )


# --- Channel balances -----------------------------------------------------------


def _all_channel_balances(
    db: Session, user_id: int
) -> tuple[dict[int, dict[int, float]], dict[int, list[tuple[models.Channel, float]]]]:
    """Every payout template's carry-in and channel balances, computed once
    per request in a single payout_day-ordered pass -- each template's
    ending balances become the next template's carry-in, fed forward
    directly, rather than each template independently re-deriving every
    prior template's full balance calculation (which was exponential:
    computing template k re-triggered a fresh computation of templates
    0..k-1, each of which re-triggered templates 0..k-2, and so on). This is
    the O(n) replacement; callers that need one template's data should index
    into the returned dicts rather than calling this per template in a loop."""
    channels = list_channels(db, user_id)
    payout_templates = list_payout_templates(db, user_id)
    # Paused expenses (Expense.active=False) are excluded here -- see #86 --
    # so they don't count toward the template's balance without needing to
    # touch the row's identity (still shown, unfiltered, on the Expenses
    # page itself via list_expenses()).
    all_expenses = [e for e in list_expenses(db, user_id) if e.active]
    # One-time expenses have no active flag -- they're all "live" until
    # deleted (individually or via Clear all) -- but share the same
    # channel_id/amount shape, so they combine into `expenses` below and
    # get subtracted from that template's channel balance exactly like a
    # recurring Expense row.
    all_one_time_expenses = list_one_time_expenses(db, user_id)

    carry_in_by_payout_template: dict[int, dict[int, float]] = {}
    balances_by_payout_template: dict[int, list[tuple[models.Channel, float]]] = {}
    # Seeded from each channel's persistent "Actual" balance (see issue #162)
    # rather than an implicit 0 -- this is the single choke point every caller
    # (channel_balances, cashflow_page_data, preview_canvas, _live_cycle_balances)
    # inherits the baseline through.
    carry: dict[int, float] = {c.id: float(c.current_amount) for c in channels}
    # Recurring Expense no longer ties to one PayoutTemplate (#240 phase 4) --
    # it used to be scoped to exactly one template's step in this chain, so
    # subtracting it once per template (inside the loop below) would now
    # double/triple-count the same bill across every template a user has
    # configured. Deduct the full active set exactly once, up front, as part
    # of the baseline every template's step then carries forward from --
    # one-time expenses stay scoped per-payout inside the loop, unaffected.
    for channel in channels:
        carry[channel.id] -= sum(
            float(e.amount) for e in all_expenses if e.channel_id == channel.id
        )
    for payout_template in payout_templates:
        carry_in_by_payout_template[payout_template.id] = carry
        # Resolved once per payout template and reused for both lookups
        # below, rather than once per lookup, to avoid N+1 queries against
        # payouts (#240 phase 2's internal PayoutTemplate->Payout
        # translation).
        payout_id = _payout_id_for_payout_template(db, payout_template.id)
        expenses: list[models.OneTimeExpense] = [
            e for e in all_one_time_expenses if e.payout_id == payout_id
        ]
        transfers = _transfers_for_payout(db, payout_id, user_id)
        goal_contributions = _goal_contributions_for_payout(db, payout_id, user_id)

        balances: list[tuple[models.Channel, float]] = []
        for channel in channels:
            net = carry.get(channel.id, 0.0)
            if payout_template.receiving_channel_id == channel.id:
                net += float(payout_template.income_amount)
            net += sum(float(t.amount) for t in transfers if t.to_channel_id == channel.id)
            net -= sum(float(t.amount) for t in transfers if t.from_channel_id == channel.id)
            net -= sum(float(e.amount) for e in expenses if e.channel_id == channel.id)
            net -= sum(float(gc.amount) for gc in goal_contributions if gc.channel_id == channel.id)
            balances.append((channel, net))
        balances_by_payout_template[payout_template.id] = balances
        carry = {c.id: net for c, net in balances}

    return carry_in_by_payout_template, balances_by_payout_template


def _carry_in_for_payout_template(
    db: Session, payout_template_id: int, user_id: int
) -> dict[int, float]:
    """Each channel's ending balance from the payout template before this
    one (in payout_day order), so a month's leftover cash chains forward
    template to template. Single-template convenience wrapper around
    `_all_channel_balances` -- don't call this in a per-template loop, call
    `_all_channel_balances` once instead."""
    carry_in_by_payout_template, _ = _all_channel_balances(db, user_id)
    return carry_in_by_payout_template.get(payout_template_id, {})


def channel_balances(
    db: Session, payout_template_id: int, user_id: int
) -> list[tuple[models.Channel, float]]:
    """Single-template convenience wrapper around `_all_channel_balances` --
    don't call this in a per-template loop (each call recomputes every
    template), call `_all_channel_balances` once instead and index into its
    result."""
    _, balances_by_payout_template = _all_channel_balances(db, user_id)
    return balances_by_payout_template.get(payout_template_id, [])


def _cashflow_warnings_from_balances(
    balances: list[tuple[models.Channel, float]],
    goals: list[models.Goal],
    payout_template_count: int,
    contributed: dict[int, float],
) -> dict[str, list[str]]:
    unfunded_channels = [c.name for c, net in balances if net < 0]
    underfunded_goals = [
        g.name
        for g in goals
        if contributed.get(g.id, 0.0) < goal_payout_amount(g, payout_template_count)
    ]
    return {"unfunded_channels": unfunded_channels, "underfunded_goals": underfunded_goals}


def cashflow_warnings(db: Session, payout_template_id: int, user_id: int) -> dict[str, list[str]]:
    balances = channel_balances(db, payout_template_id, user_id)
    goals = list_goals(db, user_id)
    payout_template_count = len(list_payout_templates(db, user_id))
    contributed = {
        c.goal_id: float(c.amount) for c in list_goal_contributions(db, payout_template_id, user_id)
    }
    return _cashflow_warnings_from_balances(balances, goals, payout_template_count, contributed)


def overview_warnings(db: Session, user_id: int) -> list[dict]:
    payout_templates = list_payout_templates(db, user_id)
    _, balances_by_payout_template = _all_channel_balances(db, user_id)
    goals = list_goals(db, user_id)
    payout_template_count = len(payout_templates)

    entries = []
    for payout_template in payout_templates:
        contributed = {
            c.goal_id: float(c.amount)
            for c in list_goal_contributions(db, payout_template.id, user_id)
        }
        warnings = _cashflow_warnings_from_balances(
            balances_by_payout_template.get(payout_template.id, []),
            goals,
            payout_template_count,
            contributed,
        )
        if warnings["unfunded_channels"] or warnings["underfunded_goals"]:
            entries.append({"payout_template": payout_template, "warnings": warnings})
    return entries


# --- Closed cycles ----------------------------------------------------------


def list_closed_cycles(db: Session, cycle_id: int, user_id: int) -> list[models.ClosedCycle]:
    stmt = (
        select(models.ClosedCycle)
        .where(
            models.ClosedCycle.cycle_id == cycle_id,
            models.ClosedCycle.user_id == user_id,
        )
        .order_by(models.ClosedCycle.closed_at.desc())
    )
    return list(db.scalars(stmt))


def list_closed_cycle_balances(
    db: Session, closed_cycle_id: int
) -> list[models.ClosedCycleBalance]:
    stmt = (
        select(models.ClosedCycleBalance)
        .where(models.ClosedCycleBalance.closed_cycle_id == closed_cycle_id)
        .order_by(models.ClosedCycleBalance.id)
    )
    return list(db.scalars(stmt))


def _live_cycle_balances(
    db: Session,
    cycle: models.PayoutTemplate,
    user_id: int,
    net_by_channel_id: dict[int, float] | None = None,
) -> list[models.ClosedCycleBalance]:
    """The live template's current per-channel breakdown, in the exact shape
    a ClosedCycle's balances would be -- shared by close_cycle (persisted)
    and the "viewing the live template" case in
    closed_cycle_history_page_data (transient, never db.add()ed, just reused
    for the template to render both cases identically). `net` includes
    carry-in from prior cycles (the real running balance, same as
    channel_balances() everywhere else in the app); income/transfers_net/
    expenses_total describe only this cycle's own activity, and generally
    won't sum to `net` on their own -- see ClosedCycleBalance's docstring.

    `net_by_channel_id` lets a caller that already has an `_all_channel_balances`
    result (e.g. close_cycle) pass its per-channel net through instead of
    triggering a second full balance-chain computation -- see that
    function's docstring for why calling it twice per request is wasteful."""
    channels = list_channels(db, user_id)
    payout_id = _payout_id_for_payout_template(db, cycle.id)
    transfers = _transfers_for_payout(db, payout_id, user_id)
    # Expense no longer ties to one PayoutTemplate (#240 phase 4) -- every
    # recurring expense counts against every template's balance now.
    expenses: list[models.Expense | models.OneTimeExpense] = [
        e for e in list_expenses(db, user_id) if e.active
    ]
    expenses += [e for e in list_one_time_expenses(db, user_id) if e.payout_id == payout_id]
    if net_by_channel_id is None:
        net_by_channel_id = {c.id: net for c, net in channel_balances(db, cycle.id, user_id)}

    balances = []
    for channel in channels:
        income = float(cycle.income_amount) if cycle.receiving_channel_id == channel.id else 0.0
        transfers_net = sum(
            float(t.amount) for t in transfers if t.to_channel_id == channel.id
        ) - sum(float(t.amount) for t in transfers if t.from_channel_id == channel.id)
        expenses_total = sum(float(e.amount) for e in expenses if e.channel_id == channel.id)
        net = net_by_channel_id.get(channel.id, 0.0)
        if income == 0 and transfers_net == 0 and expenses_total == 0 and net == 0:
            continue  # skip channels with no activity this cycle
        balances.append(
            models.ClosedCycleBalance(
                channel_name=channel.name,
                channel_color=channel.color,
                income=income,
                transfers_net=transfers_net,
                expenses_total=expenses_total,
                net=net,
            )
        )
    return balances


def close_cycle(
    db: Session, cycle_id: int, user_id: int, request_id: str | None = None
) -> models.ClosedCycle:
    """Snapshot the given cycle's current channel balances into a new dated
    ClosedCycle -- explicit, user-triggered only (no auto-snapshot on some
    inferred date, since Cycle has no real calendar anchor). The live
    template (cycle, its transfers, its expenses) is left completely
    untouched -- closing a cycle is purely additive, so there's no
    data-loss risk and no "did I already close this month" bookkeeping to
    get wrong. See issue #84.

    Also increments each channel's persistent Channel.current_amount ("Actual"
    balance, see issue #162) by this cycle's own delta (net - carry_in), not
    the full carried net -- Cycle is a reused recurring template, not a
    dated one-off, so crediting the full net would double-count a channel's
    already-counted carry-in on every subsequent close.

    `request_id` is an idempotency key, not a business concept -- see issue
    #211: without one, a double-click or a dropped-response retry re-ran the
    whole snapshot-and-credit sequence a second time, permanently
    double-applying that delta to every affected channel's current_amount
    with no undo. `closed_cycle_history_page_data` mints a fresh one on
    every page render, so a genuine subsequent close (a real repeat close
    next month, which this function must still allow -- see above) always
    carries a different key and is never affected; only a second submission
    of the exact same still-rendered form is deduped, returning the
    existing ClosedCycle instead of creating another one. Time-based
    debouncing was considered and rejected: it can't tell a rapid *repeat*
    close (a legitimate, supported use of this function) from a duplicate
    of the same click without an arbitrary window that would eventually
    block a real one."""
    cycle = _owned(db, models.PayoutTemplate, cycle_id, user_id)
    if cycle is None:
        raise OwnershipError("Cycle not found.")

    if request_id:
        duplicate = db.scalar(
            select(models.ClosedCycle).where(
                models.ClosedCycle.cycle_id == cycle_id,
                models.ClosedCycle.user_id == user_id,
                models.ClosedCycle.idempotency_key == request_id,
            )
        )
        if duplicate is not None:
            return duplicate

    channels = list_channels(db, user_id)
    carry_in_by_cycle, balances_by_cycle = _all_channel_balances(db, user_id)
    carry_in = carry_in_by_cycle.get(cycle_id, {})
    net_by_channel_id = {c.id: net for c, net in balances_by_cycle.get(cycle_id, [])}

    live_balances = _live_cycle_balances(db, cycle, user_id, net_by_channel_id=net_by_channel_id)

    closed_cycle = models.ClosedCycle(
        user_id=user_id,
        cycle_id=cycle_id,
        payout_day=cycle.payout_day,
        income_amount=cycle.income_amount,
        receiving_channel_name=(cycle.receiving_channel.name if cycle.receiving_channel else None),
        idempotency_key=request_id or None,
    )
    db.add(closed_cycle)
    db.flush()  # assigns closed_cycle.id, needed for the balance rows below

    for balance in live_balances:
        balance.closed_cycle_id = closed_cycle.id
        db.add(balance)

    for channel in channels:
        delta = net_by_channel_id.get(channel.id, 0.0) - carry_in.get(channel.id, 0.0)
        channel.current_amount = float(channel.current_amount) + delta

    db.commit()
    db.refresh(closed_cycle)
    return closed_cycle


def closed_cycle_history_page_data(
    db: Session, cycle_id: int, user_id: int, closed_cycle_id: int | None
) -> dict:
    cycle = _owned(db, models.PayoutTemplate, cycle_id, user_id)
    if cycle is None:
        raise OwnershipError("Cycle not found.")

    closed_cycles = list_closed_cycles(db, cycle_id, user_id)
    selected_cycle = None
    if closed_cycle_id is not None:
        selected_cycle = next((c for c in closed_cycles if c.id == closed_cycle_id), None)
        if selected_cycle is None:
            raise OwnershipError("Closed cycle not found.")

    balances = (
        list_closed_cycle_balances(db, selected_cycle.id)
        if selected_cycle is not None
        else _live_cycle_balances(db, cycle, user_id)
    )

    return {
        "cycle": cycle,
        "closed_cycles": closed_cycles,
        "selected_cycle": selected_cycle,
        "balances": balances,
        # A fresh idempotency key each time this page (or its htmx fragment)
        # renders -- see crud.close_cycle's docstring (issue #211). Only
        # meaningful on the live-template view (where the "Close this cycle"
        # form actually renders), but cheap enough to always include.
        "close_cycle_request_id": secrets.token_urlsafe(16),
    }


# --- Assets ---------------------------------------------------------------


def list_assets(db: Session, user_id: int) -> list[models.Asset]:
    stmt = select(models.Asset).where(models.Asset.user_id == user_id).order_by(models.Asset.id)
    return list(db.scalars(stmt))


def create_asset(db: Session, data: schemas.AssetCreate, user_id: int | None) -> models.Asset:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    asset = models.Asset(**data.model_dump(), user_id=user_id)
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return asset


def update_asset(
    db: Session, asset_id: int, data: schemas.AssetUpdate, user_id: int
) -> models.Asset | None:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    asset = _owned(db, models.Asset, asset_id, user_id)
    if asset is not None:
        asset.name = data.name
        asset.amount = data.amount
        asset.channel_id = data.channel_id
        db.commit()
        db.refresh(asset)
    return asset


def delete_asset(db: Session, asset_id: int, user_id: int) -> None:
    _delete_owned(db, models.Asset, asset_id, user_id)


def assets_page_data(db: Session, user_id: int, q: str | None = None) -> dict:
    assets = list_assets(db, user_id)
    return {
        "assets": _filter_by_name(assets, q),
        "q": q or "",
        "total_assets": sum(float(a.amount) for a in assets),
        "channels": list_channels(db, user_id),
        "show_nudge": needs_nudge(db, user_id, "assets", is_empty=not assets),
    }


# --- Goals -----------------------------------------------------------------


def list_goals(db: Session, user_id: int | None) -> list[models.Goal]:
    stmt = select(models.Goal).where(models.Goal.user_id == user_id).order_by(models.Goal.id)
    return list(db.scalars(stmt))


def create_goal(db: Session, data: schemas.GoalCreate, user_id: int | None) -> models.Goal:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    payload = data.model_dump()
    seed = payload.pop("allocated")
    # starting_allocated is the permanent seed; allocated is set to the same
    # value up front since no GoalContribution exists yet to trigger
    # _recompute_goal_allocated -- a freshly created goal should show its
    # seed immediately rather than 0 until some future recompute.
    goal = models.Goal(**payload, starting_allocated=seed, allocated=seed, user_id=user_id)
    db.add(goal)
    db.commit()
    db.refresh(goal)
    return goal


def update_goal(
    db: Session, goal_id: int, data: schemas.GoalUpdate, user_id: int
) -> models.Goal | None:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    goal = _owned(db, models.Goal, goal_id, user_id)
    if goal is not None:
        goal.name = data.name
        goal.target = data.target
        goal.months = data.months
        goal.channel_id = data.channel_id
        goal.round_up_to_hundred = data.round_up_to_hundred
        db.commit()
        db.refresh(goal)
    return goal


def _goal_placements_for_payout(
    db: Session, payout_id: int, user_id: int
) -> list[models.GoalPlacement]:
    stmt = select(models.GoalPlacement).where(
        models.GoalPlacement.payout_id == payout_id,
        models.GoalPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_goal_placements(
    db: Session, payout_template_id: int, user_id: int
) -> list[models.GoalPlacement]:
    return _goal_placements_for_payout(
        db, _payout_id_for_payout_template(db, payout_template_id), user_id
    )


def place_goal(
    db: Session, payout_template_id: int, goal_id: int, x: float, y: float, user_id: int
) -> models.GoalPlacement:
    _require_owned(db, models.PayoutTemplate, payout_template_id, user_id, "Payout template")
    _require_owned(db, models.Goal, goal_id, user_id, "Goal")
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    placement = db.scalar(
        select(models.GoalPlacement).where(
            models.GoalPlacement.payout_id == payout_id,
            models.GoalPlacement.goal_id == goal_id,
            models.GoalPlacement.user_id == user_id,
        )
    )
    if placement is None:
        placement = models.GoalPlacement(
            payout_id=payout_id, goal_id=goal_id, x=x, y=y, user_id=user_id
        )
        db.add(placement)
    else:
        placement.x = x
        placement.y = y
    db.commit()
    db.refresh(placement)
    return placement


def remove_goal_placement(db: Session, payout_template_id: int, goal_id: int, user_id: int) -> None:
    payout_id = _payout_id_for_payout_template(db, payout_template_id)
    placement = db.scalar(
        select(models.GoalPlacement).where(
            models.GoalPlacement.payout_id == payout_id,
            models.GoalPlacement.goal_id == goal_id,
            models.GoalPlacement.user_id == user_id,
        )
    )
    if placement is not None:
        db.delete(placement)
        db.commit()


def delete_goal(db: Session, goal_id: int, user_id: int) -> None:
    goal = _owned(db, models.Goal, goal_id, user_id)
    if goal is not None:
        db.query(models.GoalPlacement).filter_by(goal_id=goal_id, user_id=user_id).delete()
        db.query(models.GoalContribution).filter_by(goal_id=goal_id, user_id=user_id).delete()
        db.delete(goal)
        db.commit()


def goal_progress(goal: models.Goal) -> dict:
    remaining = max(float(goal.target) - float(goal.allocated), 0.0)
    pct = min(float(goal.allocated) / float(goal.target), 1.0) * 100 if goal.target else 0.0
    monthly_needed = float(goal.target) / goal.months if goal.months else 0.0
    return {"pct": pct, "monthly_needed": monthly_needed, "remaining": remaining}


def goal_payout_amount(goal: models.Goal, payout_template_count: int) -> float:
    monthly_needed = float(goal.target) / goal.months if goal.months else 0.0
    per_payout = monthly_needed / payout_template_count if payout_template_count else monthly_needed
    if goal.round_up_to_hundred:
        per_payout = math.ceil(per_payout / 100) * 100
    return per_payout


def goals_page_data(db: Session, user_id: int, q: str | None = None) -> dict:
    payout_template_count = len(list_payout_templates(db, user_id))
    goals = list_goals(db, user_id)
    return {
        "goals": [
            {
                "goal": g,
                **goal_progress(g),
                "per_payout": goal_payout_amount(g, payout_template_count),
            }
            for g in _filter_by_name(goals, q)
        ],
        "goals_total": len(goals),
        "q": q or "",
        "channels": list_channels(db, user_id),
        "show_nudge": needs_nudge(db, user_id, "goals", is_empty=not goals),
    }


# --- Credit lines -----------------------------------------------------------


def list_credit_lines(db: Session, user_id: int) -> list[models.CreditLine]:
    stmt = (
        select(models.CreditLine)
        .where(models.CreditLine.user_id == user_id)
        .order_by(models.CreditLine.id)
    )
    return list(db.scalars(stmt))


def create_credit_line(
    db: Session, data: schemas.CreditLineCreate, user_id: int | None
) -> models.CreditLine:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    credit_line = models.CreditLine(**data.model_dump(), user_id=user_id)
    db.add(credit_line)
    db.commit()
    db.refresh(credit_line)
    return credit_line


def update_credit_line(
    db: Session, credit_line_id: int, data: schemas.CreditLineUpdate, user_id: int
) -> models.CreditLine | None:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    credit_line = _owned(db, models.CreditLine, credit_line_id, user_id)
    if credit_line is not None:
        credit_line.name = data.name
        credit_line.limit = data.limit
        credit_line.used = data.used
        credit_line.channel_id = data.channel_id
        db.commit()
        db.refresh(credit_line)
    return credit_line


def delete_credit_line(db: Session, credit_line_id: int, user_id: int) -> None:
    _delete_owned(db, models.CreditLine, credit_line_id, user_id)


def credit_utilization(credit_line: models.CreditLine) -> dict:
    pct = (float(credit_line.used) / float(credit_line.limit) * 100) if credit_line.limit else 0.0
    level = "red" if pct >= 100 else "amber" if pct >= 80 else "ok"
    return {"pct": pct, "level": level}


def credit_page_data(db: Session, user_id: int, q: str | None = None) -> dict:
    lines = list_credit_lines(db, user_id)
    return {
        "credit_lines": [{"line": c, **credit_utilization(c)} for c in _filter_by_name(lines, q)],
        "credit_lines_total": len(lines),
        "q": q or "",
        "channels": list_channels(db, user_id),
        "show_nudge": needs_nudge(db, user_id, "credit", is_empty=not lines),
    }


# --- Composed view data -----------------------------------------------------


def next_payout_template(db: Session, user_id: int) -> models.PayoutTemplate | None:
    """The soonest-upcoming payout template. Payout templates have no
    month/year anchor (just a day-of-month), so "next" is the first one by
    payout_day — the same ordering used everywhere else they're listed."""
    payout_templates = list_payout_templates(db, user_id)
    return payout_templates[0] if payout_templates else None


class UpcomingExpenseEntry(NamedTuple):
    """A normalized row for Overview's "Upcoming" widget -- see issue #213.
    Built from both a recurring Expense (due_day as-is) and a OneTimeExpense
    tagged to the same payout template (its calendar date's day-of-month
    standing in for due_day), so the template renders one shape regardless
    of which kind of expense a row came from."""

    name: str
    channel: models.Channel
    due_day: int | None
    amount: float


class ExpenseCategoryBreakdownEntry(NamedTuple):
    name: str
    color: str
    total: float
    pct: int


def expense_category_breakdown(db: Session, user_id: int) -> dict[str, Any] | None:
    """Sums every active recurring expense plus every one-time expense
    grouped by category, for Overview's pie chart (see issue #165). Scope is
    all active expenses regardless of payout template -- matches the app's
    template-not-instance philosophy, not scoped to a single payout template
    (one-time expenses have no such scoping concept to match either way).
    Returns None when there's nothing to chart (no expenses at all)."""
    totals: dict[int | None, float] = {}
    for expense in list_expenses(db, user_id):
        if not expense.active:
            continue
        totals[expense.category_id] = totals.get(expense.category_id, 0.0) + float(expense.amount)
    for one_time_expense in list_one_time_expenses(db, user_id):
        totals[one_time_expense.category_id] = totals.get(
            one_time_expense.category_id, 0.0
        ) + float(one_time_expense.amount)
    grand_total = sum(totals.values())
    if grand_total <= 0:
        return None

    categories = {c.id: c for c in list_expense_categories(db, user_id)}
    rows: list[tuple[str, str, float]] = []
    for category_id, total in totals.items():
        if category_id is None:
            continue
        category = categories.get(category_id)
        if category is not None:
            rows.append((category.name, category.color, total))
    rows.sort(key=lambda row: row[2], reverse=True)
    # Uncategorized always sorts last, regardless of its own size, rather
    # than competing for a position among the real categories -- it's a
    # leftover bucket, not something the user chose to name/color.
    if totals.get(None, 0.0) > 0:
        rows.append(("Uncategorized", "var(--color-line)", totals[None]))

    entries = [
        ExpenseCategoryBreakdownEntry(
            name=name, color=color, total=total, pct=round(total / grand_total * 100)
        )
        for name, color, total in rows
    ]

    # The conic-gradient's own stops use the exact (unrounded) fractions --
    # only the legend's displayed percentages are rounded for readability,
    # so the pie itself never visibly drifts from the real proportions.
    stops = []
    cursor = 0.0
    for _, color, total in rows:
        start = cursor
        cursor += total / grand_total * 100
        stops.append(f"{color} {start:.4f}% {cursor:.4f}%")

    return {
        "entries": entries,
        "total": grand_total,
        "gradient": "conic-gradient(" + ", ".join(stops) + ")",
    }


def overview_page_data(db: Session, user_id: int) -> dict:
    assets = list_assets(db, user_id)
    credit_lines = list_credit_lines(db, user_id)
    total_assets = sum(float(a.amount) for a in assets)
    total_liabilities = sum(float(c.used) for c in credit_lines)
    payout_template = next_payout_template(db, user_id)
    upcoming_expenses: list[UpcomingExpenseEntry] = []
    if payout_template is not None:
        upcoming_expenses = [
            UpcomingExpenseEntry(e.name, e.channel, e.due_day, float(e.amount))
            for e in list_expenses(db, user_id)
            if e.active and not e.paid
        ]
        # OneTimeExpense has no due_day/paid/active concept (see its own
        # docstring) -- every one tagged to this payout template counts as
        # "coming up" until it's deleted, and its calendar date's
        # day-of-month fills the same "Due" column a recurring expense's
        # due_day would.
        payout_id = _payout_id_for_payout_template(db, payout_template.id)
        upcoming_expenses += [
            UpcomingExpenseEntry(e.name, e.channel, e.date.day, float(e.amount))
            for e in list_one_time_expenses(db, user_id)
            if e.payout_id == payout_id
        ]
        upcoming_expenses.sort(key=lambda e: (e.due_day is None, e.due_day))
    return {
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "net_worth": total_assets - total_liabilities,
        "goals": [{"goal": g, **goal_progress(g)} for g in list_goals(db, user_id)],
        "credit_lines": [{"line": c, **credit_utilization(c)} for c in credit_lines],
        "next_payout_template": payout_template,
        "upcoming_expenses": upcoming_expenses,
        "upcoming_expenses_total": sum(float(e.amount) for e in upcoming_expenses),
        "payout_template_warnings": overview_warnings(db, user_id),
        "expense_breakdown": expense_category_breakdown(db, user_id),
    }


def channel_presets_by_group() -> dict[str, list[dict[str, str]]]:
    groups: dict[str, list[dict[str, str]]] = {}
    for preset in CHANNEL_PRESETS:
        groups.setdefault(preset["group"], []).append(preset)
    return groups


def _most_recent_monthly_occurrence(day: int, today: date) -> date:
    """The most recent calendar date <= today whose day-of-month is `day`,
    clamped to the last day of a shorter month (e.g. day=31 in April -> 30)."""
    year, month = today.year, today.month
    clamped = min(day, calendar.monthrange(year, month)[1])
    candidate = date(year, month, clamped)
    if candidate <= today:
        return candidate
    month -= 1
    if month == 0:
        month, year = 12, year - 1
    clamped = min(day, calendar.monthrange(year, month)[1])
    return date(year, month, clamped)


def overdue_cycle_ids(db: Session, user_id: int, cycles: list[models.PayoutTemplate]) -> set[int]:
    """Cycles whose payout_day has passed this month with no ClosedCycle
    recorded since -- a UI hint only (see #134), not enforcement. Closing a
    cycle clears the hint until next month's payday passes again."""
    if not cycles:
        return set()

    today = datetime.now(UTC).date()
    # dict(Result.tuples()) is ambiguous -- Result exposes .keys(), which
    # makes dict() try mapping-style construction (subscripting the Result
    # itself) instead of treating it as an iterable of pairs. .all() first
    # materializes a plain list of tuples, sidestepping that.
    latest_closed_by_cycle: dict[int, datetime] = dict(
        db.execute(
            select(models.ClosedCycle.cycle_id, func.max(models.ClosedCycle.closed_at))
            .where(models.ClosedCycle.user_id == user_id)
            .group_by(models.ClosedCycle.cycle_id)
        )
        .tuples()
        .all()
    )

    overdue = set()
    for cycle in cycles:
        occurrence = _most_recent_monthly_occurrence(cycle.payout_day, today)
        latest_closed = latest_closed_by_cycle.get(cycle.id)
        if latest_closed is not None and latest_closed.date() >= occurrence:
            continue
        overdue.add(cycle.id)
    return overdue


def expenses_page_data(
    db: Session,
    user_id: int,
    q: str | None = None,
    channel_q: str | None = None,
    category_q: str | None = None,
    one_time_expense_q: str | None = None,
) -> dict:
    channels = list_channels(db, user_id)
    payout_templates = list_payout_templates(db, user_id)
    user = get_user(db, user_id)
    onboarding_step = (
        compute_onboarding_step(user, channels, payout_templates, _has_any_expenses(db, user_id))
        if user is not None
        else None
    )
    # Sensible defaults for the onboarding steps' pre-opened add-rows --
    # channels/payout templates have no created_at, so "latest" is just
    # highest id.
    onboarding_latest_channel = max(channels, key=lambda c: c.id) if channels else None
    onboarding_latest_payout_template = (
        max(payout_templates, key=lambda p: p.id) if payout_templates else None
    )
    # Step 3's default expense channel: whichever channel the latest payout
    # template actually deposits into (it already "has the money"), falling
    # back to the latest channel if that template has no receiving channel
    # set.
    onboarding_default_expense_channel_id = None
    if onboarding_latest_payout_template is not None:
        onboarding_default_expense_channel_id = (
            onboarding_latest_payout_template.receiving_channel_id
            or (onboarding_latest_channel.id if onboarding_latest_channel else None)
        )
    expense_categories = list_expense_categories(db, user_id)
    return {
        # Unfiltered -- these two also populate every channel_id/category_id
        # <select> on this page (payout templates, expenses, transfers,
        # ...), not just their own table, so a name search can't be applied
        # at this level.
        "channels": channels,
        "expense_categories": expense_categories,
        # Filtered, for the Channels/Categories tables' own search boxes only.
        "channels_filtered": _filter_by_name(channels, channel_q),
        "channel_q": channel_q or "",
        "categories_filtered": _filter_by_name(expense_categories, category_q),
        "category_q": category_q or "",
        "channel_types": CHANNEL_TYPES,
        "channel_preset_groups": channel_presets_by_group(),
        "payout_templates": payout_templates,
        "payouts_per_month": user.payouts_per_month if user is not None else 1,
        "overdue_cycle_ids": overdue_cycle_ids(db, user_id, payout_templates),
        "expenses": list_expenses(db, user_id, q),
        "one_time_expenses": list_one_time_expenses(db, user_id, one_time_expense_q),
        "today_iso": date.today().isoformat(),
        "q": q or "",
        "one_time_expense_q": one_time_expense_q or "",
        "onboarding_step": onboarding_step,
        "onboarding_latest_channel": onboarding_latest_channel,
        "onboarding_latest_payout_template": onboarding_latest_payout_template,
        "onboarding_default_expense_channel_id": onboarding_default_expense_channel_id,
    }


def _order_transfers(
    channels: list[models.Channel], transfers: list[models.Transfer]
) -> list[models.Transfer]:
    """Order transfers by which should be done first: a transfer out of a
    channel can't happen (in a real sense) until any transfer funding that
    channel has already landed, so sort by each transfer's from_channel's
    topological depth in the transfer graph (Kahn's algorithm), tie-broken
    by id for stability."""
    graph: dict[int, set[int]] = {c.id: set() for c in channels}
    indegree: dict[int, int] = dict.fromkeys(graph, 0)
    for t in transfers:
        if t.to_channel_id not in graph[t.from_channel_id]:
            graph[t.from_channel_id].add(t.to_channel_id)
            indegree[t.to_channel_id] += 1

    depth: dict[int, int] = {}
    ready = sorted(cid for cid, d in indegree.items() if d == 0)
    while ready:
        cid = ready.pop(0)
        depth[cid] = len(depth)
        for nxt in sorted(graph[cid]):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
        ready.sort()
    for cid in graph:
        if cid not in depth:
            depth[cid] = len(depth)

    return sorted(transfers, key=lambda t: (depth[t.from_channel_id], t.id))


def _format_amount(amount: float, symbol: str) -> str:
    sign = "-" if amount < 0 else ""
    return f"{sign}{symbol}{abs(amount):,.2f}"


def _transfer_note(
    to_channel_id: int,
    expenses: list[models.Expense | models.OneTimeExpense],
    goals: list[models.Goal],
    payout_template_count: int,
    symbol: str,
) -> str:
    parts = [
        f"{e.name} ({_format_amount(float(e.amount), symbol)})"
        for e in expenses
        if e.channel_id == to_channel_id
    ]
    parts += [
        f"{g.name} goal ({_format_amount(goal_payout_amount(g, payout_template_count), symbol)})"
        for g in goals
        if g.channel_id == to_channel_id
    ]
    if not parts:
        return "No expenses or goals tagged to this channel for this payout yet."
    return "Covers: " + ", ".join(parts)


def cashflow_page_data(db: Session, user_id: int) -> dict:
    # NOTE: the per-payout entries below are built from PayoutTemplate rows,
    # but keep the dict key "cycle" (not "payout_template") and the loop
    # variable name to match -- partials/cashflow_page.html and
    # static/js/cashflow.js read `data.cycle.id`/`data.cycle.payout_day`
    # directly and are deliberately out of scope for #240 phase 3 (see
    # CLAUDE.md/task notes: that subsystem is reworked wholesale in phase 4).
    currency_symbol = currency_symbol_for(get_user(db, user_id))
    payout_templates = list_payout_templates(db, user_id)
    channels = list_channels(db, user_id)
    goals = list_goals(db, user_id)
    # Same exclusion as _all_channel_balances -- keeps the canvas's per-
    # channel expense breakdown consistent with the balances it's shown
    # alongside (a paused expense doesn't visually deduct here either).
    all_expenses = [e for e in list_expenses(db, user_id) if e.active]
    # One-time expenses fold into the same per-payout-template breakdown
    # below (see _all_channel_balances) so the canvas's "Expenses"
    # nodes/notes stay consistent with the balances they're shown alongside.
    all_one_time_expenses = list_one_time_expenses(db, user_id)
    payout_template_count = len(payout_templates)
    goal_entries: list[dict[str, Any]] = [
        {"goal": g, "per_payout": goal_payout_amount(g, payout_template_count)} for g in goals
    ]
    # Computed once for the whole request (O(n) in the number of payout
    # templates) rather than once per template -- see `_all_channel_balances`.
    carry_in_by_payout_template, balances_by_payout_template = _all_channel_balances(db, user_id)
    payout_data = []
    for cycle in payout_templates:
        # Resolved once per payout template and reused for every lookup
        # below, rather than once per lookup, to avoid N+1 queries against
        # payouts (#240 phase 2's internal PayoutTemplate->Payout
        # translation).
        payout_id = _payout_id_for_payout_template(db, cycle.id)
        # Expense no longer ties to one PayoutTemplate (#240 phase 4) -- the
        # full active set is shown under every template's "Expenses" node
        # now (not just whichever one "owned" it before), an accepted
        # interim display quirk since every recurring bill now genuinely
        # applies to every template's balance (see _all_channel_balances).
        # This list only feeds the display breakdown below, not balance
        # math -- `balances`/`balance_by_channel` come from the already-
        # correct (deducted-once) _all_channel_balances result. Multiple
        # templates collapse into one combined section in #240's next phase,
        # which removes this duplication naturally.
        expenses: list[models.Expense | models.OneTimeExpense] = list(all_expenses)
        expenses += [e for e in all_one_time_expenses if e.payout_id == payout_id]
        transfers = _order_transfers(channels, _transfers_for_payout(db, payout_id, user_id))
        goal_contributions = _goal_contributions_for_payout(db, payout_id, user_id)
        balances = balances_by_payout_template.get(cycle.id, [])
        # Matches `cashflow_warnings`'s own (non-summing, last-write-wins)
        # dict construction so the embedded "warnings" below stay identical
        # to a direct `cashflow_warnings(db, cycle.id, user_id)` call.
        contributed_for_warnings = {c.goal_id: float(c.amount) for c in goal_contributions}
        contributed_by_goal: dict[int, float] = {}
        for gc in goal_contributions:
            contributed_by_goal[gc.goal_id] = contributed_by_goal.get(gc.goal_id, 0.0) + float(
                gc.amount
            )

        channel_placements = _channel_placements_for_payout(db, payout_id, user_id)
        goal_placements = _goal_placements_for_payout(db, payout_id, user_id)
        position_by_channel = {p.channel_id: (p.x, p.y) for p in channel_placements}
        position_by_goal = {p.goal_id: (p.x, p.y) for p in goal_placements}
        placed_channel_ids = set(position_by_channel)
        placed_goal_ids = set(position_by_goal)

        # One read-only "Expenses" node per channel, aggregating that
        # channel's expenses for this payout. Positioned client-side,
        # directly below whatever the channel's actual rendered height turns
        # out to be (see redrawCanvas) rather than a fixed server-guessed
        # offset -- channel node height varies with content (carry-in note,
        # etc.), so a fixed offset can't guarantee no overlap. items_json
        # also lets a freshly toolbox-placed channel (not yet saved, so not
        # in expenses_by_channel's server-rendered form) get its own expense
        # node synthesized client-side in placeNode().
        expenses_by_channel: dict[int, dict[str, Any]] = {}
        for expense in expenses:
            entry = expenses_by_channel.setdefault(expense.channel_id, {"total": 0.0, "items": []})
            entry["total"] += float(expense.amount)
            entry["items"].append(expense)
        for entry in expenses_by_channel.values():
            entry["items_json"] = json.dumps(
                [{"name": item.name, "amount": float(item.amount)} for item in entry["items"]]
            )

        payout_data.append(
            {
                "cycle": cycle,
                "transfers": [
                    {
                        "transfer": t,
                        "note": _transfer_note(
                            t.to_channel_id,
                            expenses,
                            goals,
                            payout_template_count,
                            currency_symbol,
                        ),
                    }
                    for t in transfers
                ],
                "goal_contributions": goal_contributions,
                "balances": balances,
                "balance_by_channel": {c.id: net for c, net in balances},
                "contributed_by_goal": contributed_by_goal,
                "carry_in": carry_in_by_payout_template.get(cycle.id, {}),
                "warnings": _cashflow_warnings_from_balances(
                    balances, goals, payout_template_count, contributed_for_warnings
                ),
                "expenses_by_channel": expenses_by_channel,
                "position_by_channel": position_by_channel,
                "position_by_goal": position_by_goal,
                "placed_channels": [c for c in channels if c.id in placed_channel_ids],
                "placed_goals": [e for e in goal_entries if e["goal"].id in placed_goal_ids],
                "available_channels": [c for c in channels if c.id not in placed_channel_ids],
                "available_goals": [e for e in goal_entries if e["goal"].id not in placed_goal_ids],
            }
        )
    return {
        "channels": channels,
        "goals": goal_entries,
        "payout_data": payout_data,
        # Page-level, not per-payout -- Cash Flow shows one section per
        # payout template, but the nudge is about the section/feature itself
        # (Transfers), so "empty" means no transfers anywhere yet, not
        # "this one payout template has none".
        "show_nudge": needs_nudge(
            db, user_id, "cashflow", is_empty=not _has_any_transfers(db, user_id)
        ),
    }


# --- Admin --------------------------------------------------------------------
# See issue #65. Gated by require_admin (app/auth.py), not a per-crud-call
# check -- these functions operate across *all* users deliberately (an
# admin's whole job here is cross-user visibility/hygiene), unlike every
# other crud.py function which scopes to one user_id.

# Same table set app/manage_users.py's assign-orphans CLI command handles --
# it now imports this constant rather than keeping its own separate copy,
# so the two can't drift apart.
ORPHANABLE_MODELS: tuple[type[Any], ...] = (
    models.Channel,
    models.PayoutTemplate,
    # Paired 1:1 with PayoutTemplate since #240 phase 2 (see
    # create_payout_template) -- kept orphan-assignable alongside it so
    # assign-orphans can't leave a user's reclaimed payout templates
    # pointing at a still-orphaned Payout row.
    models.Payout,
    models.Expense,
    models.OneTimeExpense,
    models.ExpenseCategory,
    models.Transfer,
    models.Goal,
    models.CreditLine,
    models.Asset,
    models.ClosedCycle,
)


def mask_email(email: str) -> str:
    """Partially obscure an email for display in the admin dashboard --
    keeps the first couple of local-part characters and the full domain
    (still useful for an admin to recognize/distinguish accounts) but
    replaces the rest of the local part with asterisks."""
    local, _, domain = email.partition("@")
    if not domain:
        return "*" * len(email)
    visible = local[:2]
    return f"{visible}{'*' * max(1, len(local) - len(visible))}@{domain}"


def list_users_for_admin(db: Session) -> list[dict[str, Any]]:
    users = list(db.scalars(select(models.User).order_by(models.User.created_at.desc())))
    rows = []
    for user in users:
        providers = sorted(
            {
                identity.provider
                for identity in db.scalars(
                    select(models.OAuthIdentity).where(models.OAuthIdentity.user_id == user.id)
                )
            }
        )
        channel_count = (
            db.scalar(
                select(func.count())
                .select_from(models.Channel)
                .where(models.Channel.user_id == user.id)
            )
            or 0
        )
        expense_count = (
            db.scalar(
                select(func.count())
                .select_from(models.Expense)
                .where(models.Expense.user_id == user.id)
            )
            or 0
        ) + (
            db.scalar(
                select(func.count())
                .select_from(models.OneTimeExpense)
                .where(models.OneTimeExpense.user_id == user.id)
            )
            or 0
        )
        rows.append(
            {
                "user": user,
                "masked_email": mask_email(user.email),
                "providers": providers,
                "channel_count": channel_count,
                "expense_count": expense_count,
            }
        )
    return rows


def delete_user_and_data(db: Session, user_id: int) -> None:
    """Delete a user and every row they own, in FK-dependency order (children
    before parents -- there's no ON DELETE CASCADE at the DB level, FKs
    default to RESTRICT, so deleting parents first would fail). There was
    previously no way to do this at all, CLI or otherwise -- see issue #65."""
    cycle_ids = list(
        db.scalars(select(models.ClosedCycle.id).where(models.ClosedCycle.user_id == user_id))
    )
    if cycle_ids:
        db.query(models.ClosedCycleBalance).filter(
            models.ClosedCycleBalance.closed_cycle_id.in_(cycle_ids)
        ).delete(synchronize_session=False)
    for model in (
        # 4 of these reference Payout (not PayoutTemplate directly) as of
        # #240 phase 2 -- see _payout_id_for_payout_template -- so they must
        # still come before Payout itself below. Expense references
        # PayoutTemplate directly (payout_template_id), so it isn't among
        # those 4, but still must come before PayoutTemplate further down.
        models.GoalContribution,
        models.ChannelPlacement,
        models.GoalPlacement,
        models.Transfer,
        models.Expense,
        models.OneTimeExpense,
        # Must come after the 4 Payout-referencing models above (they
        # reference it via payout_id) and before PayoutTemplate below (it
        # references PayoutTemplate via payout_template_id) -- both
        # RESTRICT, no cascade.
        models.Payout,
        # Must come after Expense/OneTimeExpense -- both reference it via
        # category_id, so deleting it first would hit the same FK RESTRICT
        # violation this whole child-before-parent ordering exists to avoid.
        models.ExpenseCategory,
        models.ClosedCycle,
        models.Goal,
        models.CreditLine,
        models.Asset,
        models.PayoutTemplate,
        models.Channel,
        models.OAuthIdentity,
    ):
        db.query(model).filter_by(user_id=user_id).delete()
    db.query(models.User).filter_by(id=user_id).delete()
    db.commit()


def list_signup_keys(db: Session) -> list[models.SignupKey]:
    return list(db.scalars(select(models.SignupKey).order_by(models.SignupKey.created_at.desc())))


def signup_key_status(key: models.SignupKey) -> Literal["active", "exhausted", "expired"]:
    if key.use_count >= key.max_uses:
        return "exhausted"
    expires_at = key.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            # SQLite (used in tests) doesn't persist tzinfo on DateTime(timezone=True) columns.
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            return "expired"
    return "active"


def revoke_signup_key(db: Session, key_id: int) -> None:
    db.query(models.SignupKey).filter_by(id=key_id).delete()
    db.commit()


def orphan_counts(db: Session) -> list[tuple[str, int]]:
    return [
        (
            model.__tablename__,
            db.scalar(select(func.count()).select_from(model).where(model.user_id.is_(None))) or 0,
        )
        for model in ORPHANABLE_MODELS
    ]


def assign_orphans_for_table(db: Session, table_name: str, target_user_id: int) -> int:
    model = next((m for m in ORPHANABLE_MODELS if m.__tablename__ == table_name), None)
    if model is None:
        raise ValueError(f"Unknown orphanable table: {table_name!r}")
    rows = db.scalars(select(model).where(model.user_id.is_(None))).all()
    for row in rows:
        row.user_id = target_user_id
    db.commit()
    return len(rows)


def admin_page_data(db: Session) -> dict[str, Any]:
    total_users = db.scalar(select(func.count()).select_from(models.User)) or 0
    week_ago = datetime.now(UTC) - timedelta(days=7)
    recent_signups = (
        db.scalar(
            select(func.count()).select_from(models.User).where(models.User.created_at >= week_ago)
        )
        or 0
    )
    signup_keys = list_signup_keys(db)
    counts = orphan_counts(db)
    return {
        "users": list_users_for_admin(db),
        "signup_keys": [(key, signup_key_status(key)) for key in signup_keys],
        "orphan_counts": counts,
        "stats": {
            "total_users": total_users,
            "recent_signups": recent_signups,
            "active_keys": sum(1 for k in signup_keys if signup_key_status(k) == "active"),
            "orphan_total": sum(count for _, count in counts),
        },
    }
