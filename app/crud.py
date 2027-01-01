import calendar
import logging
import math
import re
import secrets
import string
import zoneinfo
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, NamedTuple

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import clock, models, schemas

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


class PayoutTemplateCapExceededError(Exception):
    """Raised when creating a payout template would exceed the user's
    configured User.payouts_per_month (see issue #191)."""


class PayoutTemplateDuplicatePayoutDayError(Exception):
    """Raised when creating/editing a payout template would leave two of the
    user's payout templates sharing the same payout_day -- see issue #212.
    Checked explicitly before the write so this surfaces as a normal
    validation error instead of the DB's own UniqueConstraint violation (an
    unhandled 500)."""


class PayoutTemplateInUseError(Exception):
    """Raised when deleting a payout template that bills, one-time expenses,
    transfers or goal contributions still depend on."""


class OwnershipError(Exception):
    """Raised when a referenced row doesn't belong to the acting user."""


class AmountError(Exception):
    """An amount that must not be stored."""


class AmountTooLargeError(AmountError):
    """A total that would be stored is past what a money column holds."""


class GoalEditError(Exception):
    """A goal change that would leave the goal in an invalid state."""


class NameTakenError(Exception):
    """A name that is unique per user is already in use."""


AMOUNT_TOO_LARGE = f"Amounts can't be more than {schemas.MAX_MONEY:,.2f}."


def _require_storable(amount: float) -> None:
    # Written so that NaN, which compares false to everything, fails too.
    if not abs(round(amount, 2)) <= schemas.MAX_MONEY:
        raise AmountTooLargeError(AMOUNT_TOO_LARGE)


def _commit_unique_name(db: Session, label: str, name: str) -> None:
    """Commit a row whose only constraint a user can break is (user_id, name)."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise NameTakenError(
            f'You already have a {label} named "{name}". Choose a different name.'
        ) from exc


def _owned(db: Session, model: type[Any], id_: int, user_id: int | None) -> Any:
    return db.scalar(select(model).where(model.id == id_, model.user_id == user_id))


def _require_owned(
    db: Session, model: type[Any], id_: int | None, user_id: int | None, label: str
) -> None:
    if id_ is not None and _owned(db, model, id_, user_id) is None:
        raise OwnershipError(f"{label} not found.")


def month_label(year: int, month: int) -> str:
    """Human display label for a calendar month, e.g. "December 2026"."""
    return f"{calendar.month_name[month]} {year}"


def _viewed_month(year: int | None, month: int | None) -> tuple[int | None, int | None]:
    """A year and month from the query string, or (None, None), meaning the
    current month, if either is out of range."""
    first, last = schemas.MIN_DATE.year, schemas.MAX_DATE.year
    if (year is not None and not first <= year <= last) or (
        month is not None and not 1 <= month <= 12
    ):
        return None, None
    return year, month


def _delete_owned(db: Session, model: type[Any], id_: int, user_id: int | None) -> None:
    """Delete-if-owned for entities with no extra cleanup/validation on
    delete (contrast delete_channel/delete_payout_template's in-use checks or
    delete_goal's child cleanup, which stay bespoke)."""
    row = _owned(db, model, id_, user_id)
    if row is not None:
        db.delete(row)
        db.commit()


# --- Users --------------------------------------------------------------------

CURRENCY_SYMBOLS: dict[str, str] = {
    "PHP": "₱",
    "USD": "$",
    "EUR": "€",
    "JPY": "¥",
    "GBP": "£",
    "SGD": "$",
    "AUD": "$",
}
CURRENCY_NAMES: dict[str, str] = {
    "PHP": "Philippine Peso",
    "USD": "US Dollar",
    "EUR": "Euro",
    "JPY": "Japanese Yen",
    "GBP": "British Pound",
    "SGD": "Singapore Dollar",
    "AUD": "Australian Dollar",
}
# (code, label) pairs for the Account page's currency <select>.
CURRENCY_OPTIONS: tuple[tuple[str, str], ...] = tuple(
    (code, f"{symbol} {code} — {CURRENCY_NAMES[code]}") for code, symbol in CURRENCY_SYMBOLS.items()
)
CURRENCY_CODES: frozenset[str] = frozenset(CURRENCY_SYMBOLS)
DEFAULT_CURRENCY_SYMBOL = CURRENCY_SYMBOLS["PHP"]


def badge_text_is_white(color: str) -> bool:
    """Whether white initials reach WCAG AA (4.5:1) on a `#rrggbb` badge color.

    Black is used otherwise. A value that isn't `#rrggbb` paints no badge
    background we can measure, so it keeps the default white.
    """
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return True
    channels = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return 1.05 / (luminance + 0.05) >= 4.5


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
    {"key": "ledger", "label": "Ledger", "accent": "#2f56e8", "gold": "#91640d", "rust": "#bf3b3b"},
    {"key": "slate", "label": "Slate", "accent": "#51677d", "gold": "#7a6c51", "rust": "#93564f"},
    {"key": "forest", "label": "Forest", "accent": "#2b7353", "gold": "#7c6d2a", "rust": "#a34a3d"},
    {"key": "sunset", "label": "Sunset", "accent": "#a34e2f", "gold": "#946523", "rust": "#b23b55"},
)
PALETTE_KEYS: frozenset[str] = frozenset(p["key"] for p in PALETTE_OPTIONS)


def get_user(db: Session, user_id: int) -> models.User | None:
    return db.get(models.User, user_id)


def get_user_by_email(db: Session, email: str) -> models.User | None:
    # Case-insensitive: an OAuth provider's verified email casing isn't
    # guaranteed to match how the user (or an operator via manage_users.py)
    # originally typed it -- see issue #71.
    return db.scalar(select(models.User).where(models.User.email == email.strip().lower()))


def today_for(db: Session, user_id: int | None) -> date:
    """Today in the user's timezone. Anything a user sees or saves as "today"
    or "this month" comes from here, never from `date.today()`."""
    user = get_user(db, user_id) if user_id is not None else None
    return clock.today_in(user.timezone if user is not None else None)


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
        current_amount=data.current_amount,
        user_id=user_id,
    )
    db.add(channel)
    _commit_unique_name(db, "channel", data.name)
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
        _commit_unique_name(db, "channel", data.name)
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


def get_channel_qr(db: Session, channel_id: int, user_id: int) -> models.Channel | None:
    return _owned(db, models.Channel, channel_id, user_id)


def set_channel_qr(
    db: Session, channel_id: int, data: bytes, mimetype: str, user_id: int
) -> models.Channel | None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is not None:
        channel.qr_data = data
        channel.qr_mimetype = mimetype
        db.commit()
    return channel


def clear_channel_qr(db: Session, channel_id: int, user_id: int) -> models.Channel | None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is not None:
        channel.qr_data = None
        channel.qr_mimetype = None
        db.commit()
    return channel


def _channel_placements_for_payout(
    db: Session, payout_id: int, user_id: int | None
) -> list[models.ChannelPlacement]:
    stmt = select(models.ChannelPlacement).where(
        models.ChannelPlacement.payout_id == payout_id,
        models.ChannelPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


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
            "This channel is still used by a recurring payout, expense, "
            "one-time expense, transfer, goal contribution, goal, credit "
            "line, or asset, and can't be deleted until those are removed "
            "or reassigned."
        )

    db.query(models.ChannelPlacement).filter_by(channel_id=channel_id, user_id=user_id).delete()
    db.query(models.AndyChannelPref).filter_by(channel_id=channel_id).delete()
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
            f"You already have a recurring payout on the {ordinal_label(payout_day)} -- "
            "each recurring payout needs its own day."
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
    # A new template gets its first board straight away, dated at its next
    # occurrence: an earlier pay day is already in the accounts' actual balances.
    occurrence = _next_monthly_occurrence(data.payout_day, today_for(db, user_id))
    _create_payout(db, payout_template, occurrence)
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
        _update_current_boards(db, payout_template)
        db.commit()
        db.refresh(payout_template)
    return payout_template


def _update_current_boards(db: Session, payout_template: models.PayoutTemplate) -> None:
    """Carries an edit onto this month's board and any later one already made.
    Past months keep what they were created with."""
    month_start = today_for(db, payout_template.user_id).replace(day=1)
    boards = db.scalars(
        select(models.Payout).where(
            models.Payout.payout_template_id == payout_template.id,
            models.Payout.date >= month_start,
        )
    )
    for board in boards:
        board.income_amount = payout_template.income_amount
        board.receiving_channel_id = payout_template.receiving_channel_id
        board.date = clamp_day_to_month(
            payout_template.payout_day, board.date.year, board.date.month
        )


def delete_payout_template(db: Session, payout_template_id: int, user_id: int) -> None:
    """Refuses while anything depends on the template (node placements alone
    don't count), then removes its boards and the template itself."""
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    if payout_template is None:
        return

    payout_ids = select(models.Payout.id).where(
        models.Payout.payout_template_id == payout_template_id
    )
    in_use = db.scalar(
        select(models.Expense.id)
        .where(models.Expense.payout_template_id == payout_template_id)
        .limit(1)
    )
    for model in (models.OneTimeExpense, models.Transfer, models.GoalContribution):
        in_use = in_use or db.scalar(
            select(model.id).where(model.payout_id.in_(payout_ids)).limit(1)
        )
    if in_use is not None:
        raise PayoutTemplateInUseError(
            "This recurring payout still has recurring expenses, one-time expenses, transfers, "
            "or goal funding on it, and can't be deleted until those are removed "
            "or moved."
        )

    placement_models: tuple[type[Any], ...] = (models.ChannelPlacement, models.GoalPlacement)
    for placement_model in placement_models:
        db.query(placement_model).filter(placement_model.payout_id.in_(payout_ids)).delete(
            synchronize_session=False
        )
    months = {
        (on_date.year, on_date.month)
        for on_date in db.scalars(
            select(models.Payout.date).where(models.Payout.payout_template_id == payout_template_id)
        )
    }
    db.query(models.Payout).filter_by(payout_template_id=payout_template_id).delete()
    db.delete(payout_template)
    db.flush()
    _keep_months_in_chain(db, user_id, months)
    db.commit()


def _keep_months_in_chain(db: Session, user_id: int, months: set[tuple[int, int]]) -> None:
    """Gives any of `months` left without a board a new one, so the other
    payouts' bills are still deducted in it. From the current month on that's
    every template's real board; a past month gets one with no income."""
    templates = list_payout_templates(db, user_id)
    if not templates:
        return
    today = today_for(db, user_id)
    occupied = {(p.date.year, p.date.month) for p in list_payouts(db, user_id)}
    for year, month in sorted(months - occupied):
        if (year, month) >= (today.year, today.month):
            ensure_payouts_for_month(db, user_id, year, month)
        # None exists for a past month, or one before every template's first pay day.
        if not any((p.date.year, p.date.month) == (year, month) for p in list_payouts(db, user_id)):
            on_date = clamp_day_to_month(templates[0].payout_day, year, month)
            _create_payout(db, templates[0], on_date).income_amount = 0


# --- Expense categories ---------------------------------------------------------


def list_expense_categories(db: Session, user_id: int | None) -> list[models.ExpenseCategory]:
    stmt = select(models.ExpenseCategory).where(models.ExpenseCategory.user_id == user_id)
    return list(db.scalars(stmt.order_by(models.ExpenseCategory.name)))


def create_expense_category(
    db: Session, data: schemas.ExpenseCategoryCreate, user_id: int | None
) -> models.ExpenseCategory:
    category = models.ExpenseCategory(name=data.name, color=data.color, user_id=user_id)
    db.add(category)
    _commit_unique_name(db, "category", data.name)
    db.refresh(category)
    return category


def update_expense_category(
    db: Session, category_id: int, data: schemas.ExpenseCategoryUpdate, user_id: int
) -> models.ExpenseCategory | None:
    category = _owned(db, models.ExpenseCategory, category_id, user_id)
    if category is not None:
        category.name = data.name
        category.color = data.color
        _commit_unique_name(db, "category", data.name)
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


def list_expenses(db: Session, user_id: int) -> list[models.Expense]:
    stmt = (
        select(models.Expense).where(models.Expense.user_id == user_id).order_by(models.Expense.id)
    )
    return list(db.scalars(stmt))


def create_expense(db: Session, data: schemas.ExpenseCreate, user_id: int | None) -> models.Expense:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    _require_owned(db, models.PayoutTemplate, data.payout_template_id, user_id, "Payout")
    expense = models.Expense(**data.model_dump(), user_id=user_id)
    expense.counts_from = _bill_starts(db, data.payout_template_id, user_id)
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
    _require_owned(db, models.PayoutTemplate, data.payout_template_id, user_id, "Payout")
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is not None:
        # A bill that hasn't started counting follows its new payout; one that
        # has keeps its date, so past months don't change.
        if (
            data.payout_template_id != expense.payout_template_id
            and expense.counts_from is not None
            and expense.counts_from > today_for(db, user_id)
        ):
            expense.counts_from = _bill_starts(db, data.payout_template_id, user_id)
        expense.payout_template_id = data.payout_template_id
        expense.name = data.name
        expense.amount = data.amount
        expense.channel_id = data.channel_id
        expense.category_id = data.category_id
        expense.due_day = data.due_day
        db.commit()
        db.refresh(expense)
    return expense


def delete_expense(db: Session, expense_id: int, user_id: int) -> None:
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        return
    db.query(models.ExpensePayment).filter_by(expense_id=expense.id).delete()
    db.delete(expense)
    db.commit()


def expense_is_paid(expense: models.Expense, today: date) -> bool:
    """True only if this expense was marked paid for the real calendar month
    `today` falls in -- marking it paid doesn't persist past a month
    boundary, so there's nothing to manually reset (#236). `today` is a
    parameter (not computed inside this function) so callers can pass a
    single, consistent `today_for()` for a whole request/render."""
    return expense.paid_year == today.year and expense.paid_month == today.month


def set_expense_paid_if_changed(db: Session, expense_id: int, user_id: int, paid: bool) -> None:
    """For the edit form, which always sends the checkbox: leaves an unchanged
    mark alone, so saving a name never clears an earlier month's."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    if expense_is_paid(expense, today_for(db, user_id)) != paid:
        set_expense_paid(db, expense_id, user_id, paid)


def set_expense_paid(db: Session, expense_id: int, user_id: int, paid: bool) -> None:
    """Marks/unmarks an expense paid for the current real calendar month --
    see Expense.paid_year/paid_month's docstring and crud.expense_is_paid
    for why this auto-resets at the next month boundary with no manual
    uncheck needed (#236, reversing #85's original design)."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    today = today_for(db, user_id)
    # Not filtered by user_id: a month is unique per expense, and a row not yet
    # claimed by assign-orphans must still be found. _owned checked the expense.
    record = db.scalar(
        select(models.ExpensePayment).where(
            models.ExpensePayment.expense_id == expense.id,
            models.ExpensePayment.year == today.year,
            models.ExpensePayment.month == today.month,
        )
    )
    if paid:
        expense.paid_year = today.year
        expense.paid_month = today.month
        if record is None:
            record = models.ExpensePayment(
                expense_id=expense.id, year=today.year, month=today.month
            )
            db.add(record)
        record.user_id = user_id
    else:
        expense.paid_year = None
        expense.paid_month = None
        if record is not None:
            db.delete(record)
    try:
        db.commit()
    except IntegrityError:
        # A second request marked the same month first; the result is the same.
        db.rollback()


def set_expense_active(db: Session, expense_id: int, user_id: int, active: bool) -> None:
    """Pause/resume a recurring expense without deleting it -- see
    Expense.active's docstring (issue #86)."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    expense.active = active
    db.commit()


# --- One-time expenses ----------------------------------------------------------


def list_one_time_expenses(db: Session, user_id: int) -> list[models.OneTimeExpense]:
    stmt = (
        select(models.OneTimeExpense)
        .where(models.OneTimeExpense.user_id == user_id)
        .order_by(models.OneTimeExpense.date.desc(), models.OneTimeExpense.id.desc())
    )
    return list(db.scalars(stmt))


def is_before_this_month(on: date, today: date) -> bool:
    """A one-time expense dated before this month is kept (balances and the
    CSV export still use it) but no longer listed or counted as current
    spending."""
    return on < today.replace(day=1)


def _require_payout_template(
    db: Session, payout_template_id: int, user_id: int | None
) -> models.PayoutTemplate:
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    if payout_template is None:
        raise OwnershipError("Payout not found.")
    return payout_template


def create_one_time_expense(
    db: Session, data: schemas.OneTimeExpenseCreate, user_id: int | None
) -> models.OneTimeExpense:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    payout_template = _require_payout_template(db, data.payout_template_id, user_id)
    payout = _board_for_date(db, payout_template, data.date)
    expense = models.OneTimeExpense(
        **data.model_dump(exclude={"payout_template_id"}), payout_id=payout.id, user_id=user_id
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense


def update_one_time_expense(
    db: Session, expense_id: int, data: schemas.OneTimeExpenseUpdate, user_id: int
) -> models.OneTimeExpense | None:
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    payout_template = _require_payout_template(db, data.payout_template_id, user_id)
    expense = _owned(db, models.OneTimeExpense, expense_id, user_id)
    if expense is not None:
        # Only an edit to the date or the payout moves it to another board.
        if (
            expense.date != data.date
            or expense.payout.payout_template_id != data.payout_template_id
        ):
            expense.payout_id = _board_for_date(db, payout_template, data.date).id
        expense.name = data.name
        expense.amount = data.amount
        expense.channel_id = data.channel_id
        expense.category_id = data.category_id
        expense.date = data.date
        db.commit()
        db.refresh(expense)
    return expense


def delete_one_time_expense(db: Session, expense_id: int, user_id: int) -> None:
    _delete_owned(db, models.OneTimeExpense, expense_id, user_id)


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
        .where(models.Transfer.payout_id == payout_id, models.Transfer.user_id == user_id)
        .order_by(models.Transfer.id)
    )
    return list(db.scalars(stmt))


def list_transfers(db: Session, payout_id: int, user_id: int) -> list[models.Transfer]:
    return _transfers_for_payout(db, payout_id, user_id)


def list_all_transfers(db: Session, user_id: int) -> list[models.Transfer]:
    stmt = (
        select(models.Transfer)
        .join(models.Payout)
        .where(models.Transfer.user_id == user_id)
        .order_by(models.Payout.date, models.Payout.id, models.Transfer.id)
    )
    return list(db.scalars(stmt))


def create_transfer(db: Session, data: schemas.TransferCreate, user_id: int) -> models.Transfer:
    _require_owned(db, models.Payout, data.payout_id, user_id, "Payout")
    _require_owned(db, models.Channel, data.from_channel_id, user_id, "From channel")
    _require_owned(db, models.Channel, data.to_channel_id, user_id, "To channel")
    transfer = models.Transfer(
        payout_id=data.payout_id,
        from_channel_id=data.from_channel_id,
        to_channel_id=data.to_channel_id,
        amount=data.amount,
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


def delete_transfer(db: Session, transfer_id: int, user_id: int) -> int | None:
    """Returns the board it was on, or None if there was nothing to delete."""
    transfer = _owned(db, models.Transfer, transfer_id, user_id)
    if transfer is None:
        return None
    payout_id: int = transfer.payout_id
    _delete_owned(db, models.Transfer, transfer_id, user_id)
    return payout_id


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
    db: Session, payout_id: int, user_id: int | None
) -> list[models.GoalContribution]:
    return _goal_contributions_for_payout(db, payout_id, user_id)


def _recompute_goal_allocated(db: Session, goal_id: int, user_id: int | None) -> None:
    """Re-derives Goal.allocated from starting_allocated + contributions
    whenever a GoalContribution is added/edited/deleted. update_goal (#238)
    lets a user edit allocated directly too, but it does so by re-solving
    starting_allocated for the new value rather than calling this -- so the
    two stay consistent with each other without this function needing to
    know about that path.

    The caller flushes first and commits after, so a total too large to store
    leaves nothing changed."""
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
        allocated = goal.starting_allocated + total
        _require_storable(float(allocated))
        goal.allocated = allocated


def create_goal_contribution(
    db: Session, data: schemas.GoalContributionCreate, user_id: int
) -> models.GoalContribution:
    _require_owned(db, models.Goal, data.goal_id, user_id, "Goal")
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.Payout, data.payout_id, user_id, "Payout")
    contribution = models.GoalContribution(**data.model_dump(), user_id=user_id)
    db.add(contribution)
    db.flush()
    _recompute_goal_allocated(db, data.goal_id, user_id)
    db.commit()
    db.refresh(contribution)
    return contribution


def update_goal_contribution(
    db: Session, contribution_id: int, data: schemas.GoalContributionUpdate, user_id: int
) -> models.GoalContribution | None:
    contribution = _owned(db, models.GoalContribution, contribution_id, user_id)
    if contribution is not None:
        contribution.amount = data.amount
        db.flush()
        _recompute_goal_allocated(db, contribution.goal_id, user_id)
        db.commit()
        db.refresh(contribution)
    return contribution


def delete_goal_contribution(db: Session, contribution_id: int, user_id: int) -> int | None:
    """Returns the board it was on, or None if there was nothing to delete."""
    contribution = _owned(db, models.GoalContribution, contribution_id, user_id)
    if contribution is None:
        return None
    goal_id = contribution.goal_id
    payout_id: int = contribution.payout_id
    db.delete(contribution)
    db.flush()
    _recompute_goal_allocated(db, goal_id, user_id)
    db.commit()
    return payout_id


# --- Channel balances -----------------------------------------------------------


def payout_year_month(db: Session, payout_id: int, user_id: int) -> tuple[int | None, int | None]:
    """The month a board is in, so an action on it re-renders that month."""
    payout = _owned(db, models.Payout, payout_id, user_id)
    if payout is None:
        return None, None
    return payout.date.year, payout.date.month


def list_payouts(db: Session, user_id: int | None) -> list[models.Payout]:
    """Every board, in the order balances carry through them."""
    stmt = (
        select(models.Payout)
        .join(models.PayoutTemplate)
        .where(models.Payout.user_id == user_id)
        .order_by(models.Payout.date, models.PayoutTemplate.payout_day, models.Payout.id)
    )
    return list(db.scalars(stmt))


class BoardLedger(NamedTuple):
    """Every board's figures, keyed by payout id."""

    payouts: list[models.Payout]
    carry_in: dict[int, dict[int, float]]
    balances: dict[int, list[tuple[models.Channel, float]]]
    expenses: dict[int, list[models.Expense | models.OneTimeExpense]]


def _bill_has_started(expense: models.Expense, year: int, month: int) -> bool:
    """False for a month before the bill's `counts_from`."""
    start = expense.counts_from
    return start is None or (year, month) >= (start.year, start.month)


def _recurring_expenses_by_board(
    payouts: list[models.Payout], expenses: list[models.Expense]
) -> dict[int, list[models.Expense]]:
    """Places each bill on exactly one board per month that has boards: its own
    template's board, or else (none that month, or no template) the month's
    earliest. Never once per board (#265), and not before the bill has started."""
    months: dict[tuple[int, int], list[models.Payout]] = {}
    for payout in payouts:
        months.setdefault((payout.date.year, payout.date.month), []).append(payout)

    by_board: dict[int, list[models.Expense]] = {p.id: [] for p in payouts}
    for month, boards in months.items():
        board_by_template: dict[int | None, int] = {}
        for board in boards:
            board_by_template.setdefault(board.payout_template_id, board.id)
        for expense in expenses:
            if not _bill_has_started(expense, *month):
                continue
            target = board_by_template.get(expense.payout_template_id, boards[0].id)
            by_board[target].append(expense)
    return by_board


def _board_ledger(db: Session, user_id: int) -> BoardLedger:
    """One pass over the boards, each one's ending balances becoming the next
    one's carry-in (see #67 for why this must not recurse per board)."""
    channels = list_channels(db, user_id)
    payouts = list_payouts(db, user_id)
    # Paused expenses don't count toward any balance (#86).
    active = [e for e in list_expenses(db, user_id) if e.active]
    expenses: dict[int, list[models.Expense | models.OneTimeExpense]] = {
        payout_id: list(rows)
        for payout_id, rows in _recurring_expenses_by_board(payouts, active).items()
    }
    for one_time_expense in list_one_time_expenses(db, user_id):
        expenses.setdefault(one_time_expense.payout_id, []).append(one_time_expense)

    # {payout_id: {channel_id: net change from transfers and goal funding}}
    moved: dict[int, dict[int, float]] = {}

    def move(payout_id: int, channel_id: int, amount: float) -> None:
        board = moved.setdefault(payout_id, {})
        board[channel_id] = board.get(channel_id, 0.0) + amount

    for transfer in list_all_transfers(db, user_id):
        move(transfer.payout_id, transfer.to_channel_id, float(transfer.amount))
        move(transfer.payout_id, transfer.from_channel_id, -float(transfer.amount))
    for contribution in db.scalars(
        select(models.GoalContribution).where(models.GoalContribution.user_id == user_id)
    ):
        move(contribution.payout_id, contribution.channel_id, -float(contribution.amount))

    carry_in: dict[int, dict[int, float]] = {}
    balances: dict[int, list[tuple[models.Channel, float]]] = {}
    # Seeded from each channel's persistent "Actual" balance (#162).
    carry: dict[int, float] = {c.id: float(c.current_amount) for c in channels}
    for payout in payouts:
        carry_in[payout.id] = carry
        change = dict(moved.get(payout.id, {}))
        if payout.receiving_channel_id is not None:
            change[payout.receiving_channel_id] = change.get(
                payout.receiving_channel_id, 0.0
            ) + float(payout.income_amount)
        for expense in expenses.get(payout.id, []):
            change[expense.channel_id] = change.get(expense.channel_id, 0.0) - float(expense.amount)
        # Rounded to centavos, or a channel that nets to zero can read as short
        # by a float remainder ("-0.00"). Adding 0.0 turns -0.0 into 0.0.
        board = [
            (c, round(carry.get(c.id, 0.0) + change.get(c.id, 0.0), 2) + 0.0) for c in channels
        ]
        balances[payout.id] = board
        carry = {c.id: net for c, net in board}

    return BoardLedger(payouts, carry_in, balances, expenses)


def channel_balances(
    db: Session, payout_id: int, user_id: int
) -> list[tuple[models.Channel, float]]:
    """One board's ending balances. Don't call this per board in a loop --
    use `_board_ledger` once instead."""
    return _board_ledger(db, user_id).balances.get(payout_id, [])


def _cashflow_warnings_from_balances(
    balances: list[tuple[models.Channel, float]],
    goals: list[models.Goal],
    payout_template_count: int,
    contributed: dict[int, float],
) -> dict[str, list]:
    """Names for display, and the matching ids in the same order, since two
    channels or goals can share a name."""
    unfunded = [c for c, net in balances if net < 0]
    underfunded = [
        g
        for g in goals
        if contributed.get(g.id, 0.0) < goal_payout_amount(g, payout_template_count)
    ]
    return {
        "unfunded_channels": [c.name for c in unfunded],
        "unfunded_channel_ids": [c.id for c in unfunded],
        "underfunded_goals": [g.name for g in underfunded],
        "underfunded_goal_ids": [g.id for g in underfunded],
    }


def _contributed_by_goal(contributions: list[models.GoalContribution]) -> dict[int, float]:
    totals: dict[int, float] = {}
    for contribution in contributions:
        totals[contribution.goal_id] = totals.get(contribution.goal_id, 0.0) + float(
            contribution.amount
        )
    return totals


def cashflow_warnings(db: Session, payout_id: int, user_id: int) -> dict[str, list]:
    return _cashflow_warnings_from_balances(
        channel_balances(db, payout_id, user_id),
        list_goals(db, user_id),
        len(list_payout_templates(db, user_id)),
        _contributed_by_goal(_goal_contributions_for_payout(db, payout_id, user_id)),
    )


def overview_warnings(db: Session, user_id: int) -> list[dict]:
    """Cash flow warnings per board of one month: the current one, else the
    latest earlier month that has boards, else the earliest later one. Never
    creates boards."""
    ledger = _board_ledger(db, user_id)
    if not ledger.payouts:
        return []
    today = today_for(db, user_id)
    months = sorted({(p.date.year, p.date.month) for p in ledger.payouts})
    earlier = [m for m in months if m <= (today.year, today.month)]
    month = earlier[-1] if earlier else months[0]

    goals = list_goals(db, user_id)
    payout_template_count = len(list_payout_templates(db, user_id))
    entries = []
    boards = [p for p in ledger.payouts if (p.date.year, p.date.month) == month]
    for payout in boards:
        warnings = _cashflow_warnings_from_balances(
            ledger.balances.get(payout.id, []),
            goals,
            payout_template_count,
            _contributed_by_goal(_goal_contributions_for_payout(db, payout.id, user_id)),
        )
        if warnings["unfunded_channels"] or warnings["underfunded_goals"]:
            entries.append(
                {
                    "payout_template": payout.payout_template,
                    "date": payout.date,
                    "warnings": warnings,
                }
            )
    return entries


def phone_warnings(entries: list[dict], today: date) -> list[dict]:
    """Overview's two short summaries on a phone: the accounts that go negative,
    then the goals left underfunded, each named."""
    if not entries:
        return []
    month = entries[0]["date"]
    when = (
        "this month"
        if (month.year, month.month) == (today.year, today.month)
        else f"in {calendar.month_name[month.month]}"
    )
    blocks = []
    for kind, ids_key, red, noun, one, many in (
        (
            "unfunded_channels",
            "unfunded_channel_ids",
            True,
            "accounts",
            f"goes negative {when}",
            f"go negative {when}",
        ),
        (
            "underfunded_goals",
            "underfunded_goal_ids",
            False,
            "goals",
            "isn't fully funded on every payout",
            "aren't fully funded on every payout",
        ),
    ):
        # By id: two channels or goals can share a name.
        found: dict[int, str] = {}
        for entry in entries:
            warnings = entry["warnings"]
            found.update(zip(warnings[ids_key], warnings[kind], strict=True))
        if not found:
            continue
        names = list(found.values())
        single = len(names) == 1
        subject = names[0] if single else f"{len(names)} {noun}"
        blocks.append(
            {
                "red": red,
                "title": f"{subject} {one if single else many}",
                "detail": ""
                if single
                else _short_goal_names(names)
                if noun == "goals"
                else ", ".join(names),
            }
        )
    return blocks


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


def channel_holdings(db: Session, user_id: int) -> list[models.Channel]:
    """The channels holding money of the user's own: all but credit cards,
    which are debt."""
    return [c for c in list_channels(db, user_id) if c.channel_type != "Credit Card"]


def asset_totals(db: Session, user_id: int) -> dict[str, float]:
    """What the user has: money in channels, plus the Assets page's other ones."""
    in_channels = sum(float(c.current_amount) for c in channel_holdings(db, user_id))
    other = sum(float(a.amount) for a in list_assets(db, user_id))
    return {"total": in_channels + other, "in_channels": in_channels, "other": other}


def set_channel_balance(db: Session, channel_id: int, amount: float, user_id: int) -> None:
    channel = _owned(db, models.Channel, channel_id, user_id)
    if channel is None:
        raise OwnershipError("Channel not found.")
    channel.current_amount = amount
    db.commit()


def assets_page_data(db: Session, user_id: int) -> dict:
    assets = list_assets(db, user_id)
    return {
        "assets": assets,
        "totals": asset_totals(db, user_id),
        "holdings": channel_holdings(db, user_id),
        **add_form_defaults(
            list_channels(db, user_id), list_payout_templates(db, user_id), today_for(db, user_id)
        ),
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
    # starting_allocated is the seed (also freely editable later via
    # update_goal, #238); allocated is set to the same value up front since
    # no GoalContribution exists yet to trigger _recompute_goal_allocated --
    # a freshly created goal should show its seed immediately rather than 0
    # until some future recompute.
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
        # An unchanged value is never re-checked, so a goal stored before
        # these limits existed can still be edited.
        if data.months > schemas.MAX_GOAL_MONTHS and data.months != goal.months:
            raise GoalEditError(f"Months can't be more than {schemas.MAX_GOAL_MONTHS:,}.")
        goal.name = data.name
        goal.target = data.target
        goal.months = data.months
        goal.channel_id = data.channel_id
        if data.round_up_to_hundred is not None:
            goal.round_up_to_hundred = data.round_up_to_hundred
        # allocated is freely editable (#238), not just a one-time seed --
        # keep the invariant allocated == starting_allocated +
        # sum(GoalContribution amounts) intact by re-solving
        # starting_allocated for the new allocated value, same as
        # create_goal's seed. Skip entirely when unchanged so an untouched
        # field doesn't pick up floating-point drift on every save.
        if data.allocated != float(goal.allocated):
            contributions_total = float(goal.allocated) - float(goal.starting_allocated)
            previous = float(goal.starting_allocated)
            # Neither value may newly go negative; one that already is may
            # move toward zero, never further from it.
            floor = round(
                max(contributions_total + min(0.0, previous), min(0.0, float(goal.allocated))), 2
            )
            if round(data.allocated, 2) < floor:
                if previous >= 0 and contributions_total > 0:
                    raise GoalEditError(
                        f"{contributions_total:,.2f} has already been added to this goal from "
                        "Cash Flow, so the saved amount can't be less than that."
                    )
                if floor == 0:
                    raise GoalEditError("The saved amount can't be negative.")
                raise GoalEditError(f"The saved amount can't be less than {floor:,.2f}.")
            starting_allocated = round(data.allocated - contributions_total, 2)
            _require_storable(starting_allocated)
            goal.starting_allocated = starting_allocated
            goal.allocated = data.allocated
        db.commit()
        db.refresh(goal)
    return goal


def set_goal_round_up(db: Session, goal_id: int, round_up: bool, user_id: int) -> None:
    _require_owned(db, models.Goal, goal_id, user_id, "Goal")
    goal = _owned(db, models.Goal, goal_id, user_id)
    if goal is not None:
        goal.round_up_to_hundred = round_up
        db.commit()


def _goal_placements_for_payout(
    db: Session, payout_id: int, user_id: int | None
) -> list[models.GoalPlacement]:
    stmt = select(models.GoalPlacement).where(
        models.GoalPlacement.payout_id == payout_id,
        models.GoalPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


def delete_goal(db: Session, goal_id: int, user_id: int) -> None:
    goal = _owned(db, models.Goal, goal_id, user_id)
    if goal is not None:
        db.query(models.GoalPlacement).filter_by(goal_id=goal_id, user_id=user_id).delete()
        db.query(models.GoalContribution).filter_by(goal_id=goal_id, user_id=user_id).delete()
        db.delete(goal)
        db.commit()


def goal_progress(goal: models.Goal) -> dict:
    remaining = max(float(goal.target) - float(goal.allocated), 0.0)
    ratio = float(goal.allocated) / float(goal.target) if goal.target else 0.0
    pct = max(0.0, min(ratio, 1.0)) * 100
    monthly_needed = float(goal.target) / goal.months if goal.months else 0.0
    return {"pct": pct, "monthly_needed": monthly_needed, "remaining": remaining}


def goal_payout_amount(goal: models.Goal, payout_template_count: int) -> float:
    monthly_needed = float(goal.target) / goal.months if goal.months else 0.0
    per_payout = monthly_needed / payout_template_count if payout_template_count else monthly_needed
    if goal.round_up_to_hundred:
        per_payout = math.ceil(per_payout / 100) * 100
    return per_payout


def goals_page_data(db: Session, user_id: int) -> dict:
    payout_template_count = len(list_payout_templates(db, user_id))
    goals = list_goals(db, user_id)
    return {
        "goals": [
            {
                "goal": g,
                **goal_progress(g),
                "per_payout": goal_payout_amount(g, payout_template_count),
            }
            for g in goals
        ],
        "saved_total": sum(float(g.allocated) for g in goals),
        "target_total": sum(float(g.target) for g in goals),
        **add_form_defaults(
            list_channels(db, user_id), list_payout_templates(db, user_id), today_for(db, user_id)
        ),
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


def credit_page_data(db: Session, user_id: int) -> dict:
    lines = list_credit_lines(db, user_id)
    used_total = sum(float(c.used) for c in lines)
    limit_total = sum(float(c.limit) for c in lines)
    return {
        "credit_lines": [
            {"line": c, "available": float(c.limit) - float(c.used), **credit_utilization(c)}
            for c in lines
        ],
        "used_total": used_total,
        "limit_total": limit_total,
        "used_pct": used_total / limit_total * 100 if limit_total else 0.0,
        **add_form_defaults(
            list_channels(db, user_id), list_payout_templates(db, user_id), today_for(db, user_id)
        ),
        "channels": list_channels(db, user_id),
        "show_nudge": needs_nudge(db, user_id, "credit", is_empty=not lines),
    }


# --- Composed view data -----------------------------------------------------


def next_payout_occurrence(
    payout_templates: list[models.PayoutTemplate], today: date
) -> tuple[list[models.PayoutTemplate], date] | None:
    """The soonest payout date on or after `today` (this month's if any day is
    still ahead, else next month's first) and every payout arriving on it: a
    short month can put two days, like the 30th and 31st, on one date."""
    if not payout_templates:
        return None
    next_year, next_month = (
        (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    )
    occurrences = []
    for template in payout_templates:
        on_date = clamp_day_to_month(template.payout_day, today.year, today.month)
        if on_date < today:
            on_date = clamp_day_to_month(template.payout_day, next_year, next_month)
        occurrences.append((template, on_date))
    soonest = min(on_date for _, on_date in occurrences)
    return [template for template, on_date in occurrences if on_date == soonest], soonest


def add_form_defaults(
    channels: list[models.Channel], payout_templates: list[models.PayoutTemplate], today: date
) -> dict[str, int | None]:
    """What an add form starts with: the next payout to arrive and the account
    it lands in, rather than whatever happens to sort first."""
    occurrence = next_payout_occurrence(payout_templates, today)
    upcoming = occurrence[0][0] if occurrence else None
    channel_id = upcoming.receiving_channel_id if upcoming else None
    if channel_id is None and channels:
        channel_id = channels[0].id
    return {
        "default_payout_id": upcoming.id if upcoming else None,
        "default_channel_id": channel_id,
    }


class UpcomingExpenseEntry(NamedTuple):
    """A normalized row for Overview's "Upcoming" widget -- see issue #213.
    Built from both a recurring Expense (due_day as-is) and a OneTimeExpense
    on the named payout template (its calendar date's day-of-month
    standing in for due_day), so the template renders one shape regardless
    of which kind of expense a row came from."""

    name: str
    channel: models.Channel
    due_day: int | None
    amount: float


class ExpenseCategoryBreakdownEntry(NamedTuple):
    name: str
    color: str | None
    total: float
    pct: int
    path: str


# Overview shows this much of a list; the rest is on the section's own page.
OVERVIEW_ROWS = 3
OVERVIEW_CATEGORIES = 4


def _short_goal_names(names: list[str]) -> str:
    """ "Emergency, Wedding, Vacation +1 more": the line under "4 goals", which
    already says what these are, so "Fund" is dropped."""
    shown = ", ".join(n.removesuffix(" Fund") for n in names[:OVERVIEW_ROWS])
    more = len(names) - OVERVIEW_ROWS
    return f"{shown} +{more} more" if more > 0 else shown


def _donut_arc(start: float, share: float) -> str:
    """The SVG path for one slice of Overview's donut (centre 100, radius 80),
    from `start` of the way round, clockwise from the top. A whole circle is
    drawn as two halves, since an arc can't end where it began."""

    def point(fraction: float) -> str:
        angle = 2 * math.pi * fraction
        return f"{100 + 80 * math.sin(angle):.2f} {100 - 80 * math.cos(angle):.2f}"

    if share >= 0.9999:
        return f"M{point(0)}A80 80 0 0 1 {point(0.5)}A80 80 0 0 1 {point(0)}"
    large = int(share > 0.5)
    return f"M{point(start)}A80 80 0 {large} 1 {point(start + share)}"


def expense_category_breakdown(db: Session, user_id: int) -> dict[str, Any] | None:
    """Sums every active recurring expense plus this month's one-time expenses
    grouped by category, for Overview's pie chart (see issue #165). Scope is
    all active expenses regardless of payout template -- matches the app's
    template-not-instance philosophy, not scoped to a single payout template
    (one-time expenses have no such scoping concept to match either way).
    Returns None when there's nothing to chart."""
    totals: dict[int | None, float] = {}
    for expense in list_expenses(db, user_id):
        if not expense.active:
            continue
        totals[expense.category_id] = totals.get(expense.category_id, 0.0) + float(expense.amount)
    today = today_for(db, user_id)
    for one_time_expense in list_one_time_expenses(db, user_id):
        if (one_time_expense.date.year, one_time_expense.date.month) != (today.year, today.month):
            continue
        totals[one_time_expense.category_id] = totals.get(
            one_time_expense.category_id, 0.0
        ) + float(one_time_expense.amount)
    grand_total = sum(totals.values())
    if grand_total <= 0:
        return None

    categories = {c.id: c for c in list_expense_categories(db, user_id)}
    rows: list[tuple[str, str | None, float]] = []
    for category_id, total in totals.items():
        if category_id is None:
            continue
        category = categories.get(category_id)
        if category is not None:
            rows.append((category.name, category.color, total))
    rows.sort(key=lambda row: row[2], reverse=True)
    rest = rows[OVERVIEW_CATEGORIES:]
    if rest:
        other = sum(row[2] for row in rest)
        rows = [*rows[:OVERVIEW_CATEGORIES], (f"Other ({len(rest)})", "#5a4fa0", other)]
    # Uncategorized always sorts last, regardless of its own size, rather
    # than competing for a position among the real categories -- it's a
    # leftover bucket, not something the user chose to name/color.
    if totals.get(None, 0.0) > 0:
        rows.append(("Uncategorized", None, totals[None]))

    entries = []
    cursor = 0.0
    for name, color, total in rows:
        share = total / grand_total
        entries.append(
            ExpenseCategoryBreakdownEntry(
                name, color, total, round(share * 100), _donut_arc(cursor, share)
            )
        )
        cursor += share

    return {"entries": entries, "total": grand_total}


def overview_warning_rows(entries: list[dict]) -> dict[str, Any]:
    """Overview's warnings on a desktop: a row for each account that goes
    negative and one for the underfunded goals, each tagged with the payout
    days it happens on. `days` lines up across rows, None where not affected."""
    columns = list(dict.fromkeys(e["payout_template"].payout_day for e in entries))
    # By id: two channels or goals can share a name.
    accounts: dict[int, tuple[str, set[int]]] = {}
    goals: dict[int, str] = {}
    goal_days: set[int] = set()
    for entry in entries:
        day = entry["payout_template"].payout_day
        warnings = entry["warnings"]
        for item_id, name in zip(
            warnings["unfunded_channel_ids"], warnings["unfunded_channels"], strict=True
        ):
            accounts.setdefault(item_id, (name, set()))[1].add(day)
        for item_id, name in zip(
            warnings["underfunded_goal_ids"], warnings["underfunded_goals"], strict=True
        ):
            goals[item_id] = name
            goal_days.add(day)

    def tags(days: set[int]) -> list[str | None]:
        return [ordinal_label(day) if day in days else None for day in columns]

    rows = [
        {"red": True, "subject": name, "verb": "goes negative", "detail": "", "days": tags(days)}
        for name, days in list(accounts.values())[:OVERVIEW_ROWS]
    ]
    if goals:
        single = len(goals) == 1
        names = list(goals.values())
        rows.append(
            {
                "red": False,
                "subject": names[0] if single else f"{len(names)} goals",
                "verb": "isn't fully funded" if single else "aren't fully funded",
                "detail": "" if single else _short_goal_names(names),
                "days": tags(goal_days),
            }
        )
    return {"rows": rows, "payouts": len(columns)}


def overview_page_data(db: Session, user_id: int) -> dict:
    warnings = overview_warnings(db, user_id)
    credit_lines = list_credit_lines(db, user_id)
    total_assets = asset_totals(db, user_id)["total"]
    total_liabilities = sum(float(c.used) for c in credit_lines)
    today = today_for(db, user_id)
    payout_templates = list_payout_templates(db, user_id)
    occurrence = next_payout_occurrence(payout_templates, today)
    payout_label = None
    upcoming_expenses: list[UpcomingExpenseEntry] = []
    if occurrence is not None:
        named, on_date = occurrence
        payout_label = " & ".join(ordinal_label(p.payout_day) for p in named)
        # A bill with no payout (legacy rows) comes out of the month's earliest
        # board (_recurring_expenses_by_board), so it's listed with that one.
        named_ids = {p.id for p in named}
        template_ids: set[int | None] = set(named_ids)
        if payout_templates[0].id in named_ids:
            template_ids.add(None)
        # Paid is per month, so ask about the month this payout falls in.
        upcoming_expenses = [
            UpcomingExpenseEntry(e.name, e.channel, e.due_day, float(e.amount))
            for e in list_expenses(db, user_id)
            if e.active and e.payout_template_id in template_ids and not expense_is_paid(e, on_date)
        ]
        # OneTimeExpense has no due_day/paid/active concept -- every one
        # dated this month counts as "coming up" until it's deleted, and its
        # day-of-month fills the same "Due" column.
        upcoming_expenses += [
            UpcomingExpenseEntry(e.name, e.channel, e.date.day, float(e.amount))
            for e in list_one_time_expenses(db, user_id)
            # By the board it's deducted from, which can be a month before the
            # expense's own date.
            if (e.payout.date.year, e.payout.date.month) == (on_date.year, on_date.month)
            and e.payout.payout_template_id in named_ids
        ]
        upcoming_expenses.sort(key=lambda e: (e.due_day is None, e.due_day))
    return {
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "net_worth": total_assets - total_liabilities,
        "goals": [{"goal": g, **goal_progress(g)} for g in list_goals(db, user_id)],
        "credit_lines": [{"line": c, **credit_utilization(c)} for c in credit_lines],
        "next_payout_label": payout_label,
        "upcoming_expenses": upcoming_expenses,
        "upcoming_expenses_total": sum(float(e.amount) for e in upcoming_expenses),
        "warning_rows": overview_warning_rows(warnings),
        "phone_warnings": phone_warnings(warnings, today),
        "expense_breakdown": expense_category_breakdown(db, user_id),
    }


def channel_presets_by_group() -> dict[str, list[dict[str, str]]]:
    groups: dict[str, list[dict[str, str]]] = {}
    for preset in CHANNEL_PRESETS:
        groups.setdefault(preset["group"], []).append(preset)
    return groups


def clamp_day_to_month(day: int, year: int, month: int) -> date:
    """`day` as a real date within (year, month), clamped to that month's
    last day if it's shorter (e.g. day=31 in April -> April 30). The shared
    month-arithmetic core behind `most_recent_monthly_occurrence` (clamps
    against *today*) and `ensure_payouts_for_month` (clamps into whatever
    target month navigation/lazy-generation asks for)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def most_recent_monthly_occurrence(day: int, today: date) -> date:
    """The most recent calendar date <= today whose day-of-month is `day`,
    clamped to the last day of a shorter month (e.g. day=31 in April -> 30).
    Dates a new template's first board (relative to today) and picks the
    board for a one-time expense (relative to its date)."""
    candidate = clamp_day_to_month(day, today.year, today.month)
    if candidate <= today:
        return candidate
    month, year = today.month - 1, today.year
    if month == 0:
        month, year = 12, year - 1
    return clamp_day_to_month(day, year, month)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """(year, month) shifted by `delta` whole months (either direction) --
    the plain calendar arithmetic behind Cash Flow's prev/next navigation."""
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), clamp_day_to_month(31, year, month)


def _board_in_month(
    db: Session, payout_template_id: int, year: int, month: int
) -> models.Payout | None:
    month_start, month_end = _month_bounds(year, month)
    return db.scalar(
        select(models.Payout)
        .where(
            models.Payout.payout_template_id == payout_template_id,
            models.Payout.date >= month_start,
            models.Payout.date <= month_end,
        )
        .order_by(models.Payout.date)
        .limit(1)
    )


def _copy_placements_forward(db: Session, payout: models.Payout) -> None:
    """Gives a new board the node positions (never amounts) of the same
    template's most recent earlier board that has any."""
    earlier = db.scalars(
        select(models.Payout)
        .where(
            models.Payout.payout_template_id == payout.payout_template_id,
            models.Payout.date < payout.date,
        )
        .order_by(models.Payout.date.desc())
    )
    for prior in earlier:
        channel_placements = _channel_placements_for_payout(db, prior.id, payout.user_id)
        goal_placements = _goal_placements_for_payout(db, prior.id, payout.user_id)
        if not channel_placements and not goal_placements:
            continue
        for channel_placement in channel_placements:
            db.add(
                models.ChannelPlacement(
                    user_id=payout.user_id,
                    payout_id=payout.id,
                    channel_id=channel_placement.channel_id,
                    x=channel_placement.x,
                    y=channel_placement.y,
                    saved_by_user=channel_placement.saved_by_user,
                    expense_x=channel_placement.expense_x,
                    expense_y=channel_placement.expense_y,
                    sort_order=channel_placement.sort_order,
                )
            )
        for goal_placement in goal_placements:
            db.add(
                models.GoalPlacement(
                    user_id=payout.user_id,
                    payout_id=payout.id,
                    goal_id=goal_placement.goal_id,
                    x=goal_placement.x,
                    y=goal_placement.y,
                    saved_by_user=goal_placement.saved_by_user,
                )
            )
        break


def _next_monthly_occurrence(day: int, today: date) -> date:
    """The earliest calendar date >= today whose day-of-month is `day`, clamped
    like `most_recent_monthly_occurrence`. Dates a new template's first board."""
    this_month = clamp_day_to_month(day, today.year, today.month)
    if this_month >= today:
        return this_month
    return clamp_day_to_month(day, *_shift_month(today.year, today.month, 1))


def _bill_starts(db: Session, template_id: int | None, user_id: int | None) -> date | None:
    """A new bill's `counts_from`: its payout's next pay day on or after today,
    however long ago the payout's first board was. Earlier pay is already in
    the channels' `current_amount`."""
    if template_id is None:
        return None
    template = _owned(db, models.PayoutTemplate, template_id, user_id)
    if template is None:
        return None
    return _next_monthly_occurrence(template.payout_day, today_for(db, user_id))


def template_starts(db: Session, user_id: int | None) -> dict[int, date]:
    """Each template's first board date; no board is made for an earlier one."""
    stmt = (
        select(models.Payout.payout_template_id, func.min(models.Payout.date))
        .where(models.Payout.user_id == user_id)
        .group_by(models.Payout.payout_template_id)
    )
    return {template_id: first for template_id, first in db.execute(stmt)}


def _create_payout(
    db: Session, payout_template: models.PayoutTemplate, on_date: date
) -> models.Payout:
    """The one place a board is created. Flushes, doesn't commit."""
    payout = models.Payout(
        user_id=payout_template.user_id,
        payout_template_id=payout_template.id,
        date=on_date,
        income_amount=payout_template.income_amount,
        receiving_channel_id=payout_template.receiving_channel_id,
    )
    db.add(payout)
    db.flush()
    _copy_placements_forward(db, payout)
    return payout


def _board_for_date(
    db: Session, payout_template: models.PayoutTemplate, on_date: date
) -> models.Payout:
    """The template's board for its latest occurrence on or before `on_date`
    (e.g. Dec 3 with a "30th" template is the Nov 30 board). A month without
    it gets every template's board, never just this one. An occurrence before
    the user's history starts doesn't create that old month (its income and
    bills would shift every later balance) but uses the earliest board."""
    occurrence = most_recent_monthly_occurrence(payout_template.payout_day, on_date)
    year, month = occurrence.year, occurrence.month
    existing = _board_in_month(db, payout_template.id, year, month)
    if existing is not None:
        return existing
    boards = list_payouts(db, payout_template.user_id)
    if boards and (year, month) < (boards[0].date.year, boards[0].date.month):
        return boards[0]
    ensure_payouts_for_month(db, payout_template.user_id, year, month)
    created = _board_in_month(db, payout_template.id, year, month)
    if created is not None:
        return created
    # The occurrence is before this template's first pay day.
    boards = list_payouts(db, payout_template.user_id)
    earlier = [board for board in boards if board.date <= on_date]
    return earlier[-1] if earlier else boards[0]


def ensure_payouts_for_month(db: Session, user_id: int | None, year: int, month: int) -> None:
    """One board per PayoutTemplate in (year, month), filling in whatever's
    missing from its first pay day on. Flushes (not commits)."""
    starts = template_starts(db, user_id)
    for template in list_payout_templates(db, user_id):
        on_date = clamp_day_to_month(template.payout_day, year, month)
        if on_date < starts.get(template.id, on_date):
            continue
        if _board_in_month(db, template.id, year, month) is None:
            _create_payout(db, template, on_date)


@dataclass
class BillGroup:
    """One payout's recurring expenses, as the phone layout heads them."""

    total: float = 0.0
    paused: int = 0


def _group_bills(
    expenses: list[models.Expense],
) -> tuple[list[models.Expense], dict[int | None, BillGroup]]:
    """Recurring expenses in payout-day order (no payout last), and each
    payout's total. Paused bills aren't deducted, so they aren't counted."""
    ordered = sorted(
        expenses,
        key=lambda e: (
            e.payout_template is None,
            e.payout_template.payout_day if e.payout_template else 0,
            e.payout_template_id or 0,
            e.id,
        ),
    )
    groups: dict[int | None, BillGroup] = {}
    for expense in ordered:
        group = groups.setdefault(expense.payout_template_id, BillGroup())
        if expense.active:
            group.total += float(expense.amount)
        else:
            group.paused += 1
    return ordered, groups


def _upcoming_first(
    expenses: list[models.Expense],
    payout_templates: list[models.PayoutTemplate],
    today: date,
) -> dict[int, int]:
    """Each bill's place in the phone list: its payout groups starting from the
    next one to arrive and wrapping round, bills with no payout last."""
    occurrence = next_payout_occurrence(payout_templates, today)
    start = min(t.payout_day for t in occurrence[0]) if occurrence else 0
    ordered = sorted(
        expenses,
        key=lambda e: (
            e.payout_template is None,
            e.payout_template is not None and e.payout_template.payout_day < start,
        ),
    )
    return {expense.id: place for place, expense in enumerate(ordered, start=1)}


def expenses_page_data(
    db: Session,
    user_id: int,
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
    today = today_for(db, user_id)
    # This month's and any dated later, so a new month starts empty.
    one_time_expenses = [
        e for e in list_one_time_expenses(db, user_id) if not is_before_this_month(e.date, today)
    ]
    # Already newest first, so this keeps that order.
    one_time_months = dict.fromkeys((e.date.year, e.date.month) for e in one_time_expenses)
    expenses, bill_groups = _group_bills(list_expenses(db, user_id))
    return {
        **add_form_defaults(channels, payout_templates, today),
        "bill_order": _upcoming_first(expenses, payout_templates, today),
        "channels": channels,
        "expense_categories": expense_categories,
        "channel_types": CHANNEL_TYPES,
        "channel_preset_groups": channel_presets_by_group(),
        "payout_templates": payout_templates,
        "payouts_per_month": user.payouts_per_month if user is not None else 1,
        "expenses": expenses,
        "bill_groups": bill_groups,
        "one_time_expenses": one_time_expenses,
        "one_time_month_options": [
            (f"{year}-{month:02d}", month_label(year, month)) for year, month in one_time_months
        ],
        "show_payout_notice": user is not None and user.needs_payout_review,
        "today": today,
        "today_iso": today.isoformat(),
        "onboarding_step": onboarding_step,
        "onboarding_latest_channel": onboarding_latest_channel,
        "onboarding_latest_payout_template": onboarding_latest_payout_template,
        "onboarding_default_expense_channel_id": onboarding_default_expense_channel_id,
    }


def _money(amount: float, symbol: str) -> str:
    sign = "-" if amount < 0 else ""
    return f"{sign}{symbol}{abs(amount):,.2f}"


def _short_date(value: date) -> str:
    return f"{calendar.month_abbr[value.month]} {value.day}"


def _long_date(value: date) -> str:
    return f"{calendar.day_abbr[value.weekday()]}, {_short_date(value)}"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _focus_payout(
    payouts: list[models.Payout], unsent: set[int], today: date
) -> models.Payout | None:
    """The payout being worked on: the latest one that has arrived while it
    still has transfers to send (or arrives today), else the next one."""
    arrived = [p for p in payouts if p.date <= today]
    if arrived and (arrived[-1].date == today or arrived[-1].id in unsent):
        return arrived[-1]
    coming = [p for p in payouts if p.date > today]
    if coming:
        return coming[0]
    return arrived[-1] if arrived else None


def _unsent_counts(db: Session, user_id: int) -> dict[int, int]:
    counts: dict[int, int] = {}
    transfers = select(models.Transfer.payout_id).where(
        models.Transfer.user_id == user_id, models.Transfer.sent.is_(False)
    )
    contributions = select(models.GoalContribution.payout_id).where(
        models.GoalContribution.user_id == user_id, models.GoalContribution.sent.is_(False)
    )
    for stmt in (transfers, contributions):
        for payout_id in db.scalars(stmt):
            counts[payout_id] = counts.get(payout_id, 0) + 1
    return counts


def pending_transfer_count(db: Session, user_id: int) -> int:
    """The menu's count: transfers not yet sent on the upcoming payout. Never
    creates boards."""
    counts = _unsent_counts(db, user_id)
    focus = _focus_payout(list_payouts(db, user_id), set(counts), today_for(db, user_id))
    return counts.get(focus.id, 0) if focus is not None else 0


def _paid_expense_ids(db: Session, user_id: int, year: int, month: int) -> set[int]:
    stmt = select(models.ExpensePayment.expense_id).where(
        models.ExpensePayment.year == year,
        models.ExpensePayment.month == month,
        models.ExpensePayment.expense_id.in_(
            select(models.Expense.id).where(models.Expense.user_id == user_id)
        ),
    )
    return set(db.scalars(stmt))


def _next_date_after(
    payouts: list[models.Payout], templates: list[models.PayoutTemplate], after: date
) -> date | None:
    """The first payout date after `after`, whether or not its board exists."""
    later = [p.date for p in payouts if p.date > after]
    occurrence = next_payout_occurrence(templates, after + timedelta(days=1))
    if occurrence is not None:
        later.append(occurrence[1])
    return min(later, default=None)


def _feeds_bills(
    channel_id: int, bill_channels: set[int], edges: dict[int, set[int]], seen: set[int]
) -> bool:
    """Whether a bill is paid from this channel, or from one it sends on to."""
    if channel_id in bill_channels:
        return True
    seen.add(channel_id)
    return any(
        _feeds_bills(nxt, bill_channels, edges, seen)
        for nxt in edges.get(channel_id, ())
        if nxt not in seen
    )


def _send_depth(channel_id: int, incoming: dict[int, set[int]], seen: frozenset[int]) -> int:
    """How many transfers deep a channel sits, so money arrives before it is
    sent on. A loop counts as its own start."""
    if channel_id in seen:
        return 0
    before = incoming.get(channel_id, set())
    return max(
        (1 + _send_depth(source, incoming, seen | {channel_id}) for source in before), default=0
    )


def _board_moves(
    db: Session, user_id: int, payout: models.Payout, template_count: int
) -> list[dict[str, Any]]:
    """A board's transfers and goal funding as one list."""
    moves: list[dict[str, Any]] = [
        {
            "key": f"move-t-{t.id}",
            "url": f"/transfers/{t.id}",
            "from_id": t.from_channel_id,
            "to_id": t.to_channel_id,
            "goal": None,
            "amount": float(t.amount),
            "sent": t.sent,
            "top_up": t.top_up,
        }
        for t in _transfers_for_payout(db, payout.id, user_id)
    ]
    moves += [
        {
            "key": f"move-g-{c.id}",
            "url": f"/goal-contributions/{c.id}",
            "from_id": c.channel_id,
            "to_id": None,
            "goal": c.goal,
            "per_payout": goal_payout_amount(c.goal, template_count),
            "amount": float(c.amount),
            "sent": c.sent,
            "top_up": False,
        }
        for c in sorted(_goal_contributions_for_payout(db, payout.id, user_id), key=lambda c: c.id)
    ]
    return moves


def _board_bills(
    expenses: list[models.Expense | models.OneTimeExpense],
    paid_ids: set[int],
    checkable: bool,
    past_month: bool,
    overdue: bool,
    due_chip: tuple[str, str],
) -> list[dict[str, Any]]:
    bills = []
    for expense in expenses:
        recurring = isinstance(expense, models.Expense)
        paid = recurring and expense.id in paid_ids
        if not recurring:
            chip = (f"Spent {_short_date(expense.date)}", "gray")
        elif paid:
            chip = ("Paid", "gray")
        elif past_month:
            # No record isn't the same as unpaid (see CLAUDE.md, Calendar).
            chip = ("No record", "gray")
        elif overdue:
            chip = ("Overdue", "red")
        else:
            chip = due_chip
        bills.append(
            {
                "name": expense.name,
                "channel": expense.channel,
                "amount": float(expense.amount),
                "expense_id": expense.id if recurring else None,
                "paid": paid,
                "checkable": recurring and checkable,
                "chip": chip,
            }
        )
    return bills


def _why(
    move: dict[str, Any],
    channels: dict[int, models.Channel],
    bills_by_channel: dict[int, list[dict[str, Any]]],
    onward: dict[int, list[str]],
    symbol: str,
) -> tuple[str, bool]:
    """Why a transfer is needed, and whether to call it out."""
    amount = _money(move["amount"], symbol)
    if move["goal"] is not None:
        per_payout = move["per_payout"]
        text = f"Set aside · {amount} of {_money(per_payout, symbol)} for this payout"
        return text, move["amount"] < per_payout
    to = channels[move["to_id"]]
    if move["top_up"]:
        return f"Top-up so {to.name} does not end short", False
    own = bills_by_channel.get(to.id, [])
    if own:
        total = _money(sum(b["amount"] for b in own), symbol)
        if len(own) > 2:
            return f"Covers {len(own)} bills ({total})", False
        return f"Covers {' and '.join(b['name'] for b in own)} ({total})", False
    if onward.get(to.id):
        return f"Then moves on to {', '.join(onward[to.id])}", False
    return ("Pays down the card" if to.channel_type == "Credit Card" else "Savings"), False


def _steps(
    moves: list[dict[str, Any]], channels: dict[int, models.Channel]
) -> list[dict[str, Any]]:
    """Moves grouped by the account that sends them, in the order to do them."""
    incoming: dict[int, set[int]] = {}
    for move in moves:
        if move["to_id"] is not None:
            incoming.setdefault(move["to_id"], set()).add(move["from_id"])
    rows = {
        source: sorted(
            (m for m in moves if m["from_id"] == source),
            key=lambda m: (m["goal"] is not None, not m["urgent"]),
        )
        for source in dict.fromkeys(m["from_id"] for m in moves)
    }
    depth = {source: _send_depth(source, incoming, frozenset()) for source in rows}
    # Accounts at the same depth follow the rows that fund them, so step 2 is
    # the first account step 1 sends to.
    funded: dict[int, int] = {}
    sources: list[int] = []
    for level in sorted(set(depth.values())):
        here = sorted(
            (i for i in rows if depth[i] == level),
            key=lambda i: (funded.get(i, len(funded)), channels[i].name),
        )
        for source in here:
            sources.append(source)
            for move in rows[source]:
                if move["to_id"] is not None:
                    funded.setdefault(move["to_id"], len(funded))
    number = {source: n for n, source in enumerate(sources, 1)}
    steps = []
    for source in sources:
        mine = rows[source]
        sent = sum(m["sent"] for m in mine)
        waits = sorted(
            {number[m["from_id"]] for m in moves if m["to_id"] == source and not m["sent"]}
        )
        all_sent = sent == len(mine)
        steps.append(
            {
                "number": number[source],
                "channel": channels[source],
                "moves": mine,
                "count": len(mine),
                "total": sum(m["amount"] for m in mine),
                "sent": sent,
                "all_sent": all_sent,
                "waits": [] if all_sent else [n for n in waits if n != number[source]],
            }
        )
    return steps


class _MapNode(NamedTuple):
    channel_id: int
    column: int
    row: int


def _map_layout(
    start: int | None,
    ids: list[int],
    pairs: dict[tuple[int, int], float],
    needs_money: set[int],
    order: dict[int, int],
) -> tuple[list[_MapNode], dict[int, int]]:
    """A left-to-right tree from the receiving account: each account hangs off
    the one that sends it the most. Returns the nodes (with their grid column
    and row) and each node's parent. Siblings keep the user's own order, else
    the ones a bill depends on come first."""
    parent: dict[int, int] = {}

    def above(ancestor: int, node: int | None) -> bool:
        while node is not None:
            if node == ancestor:
                return True
            node = parent.get(node)
        return False

    for (source, target), _ in sorted(pairs.items(), key=lambda item: -item[1]):
        if target != start and target not in parent and not above(target, source):
            parent[target] = source

    def children(node: int) -> list[int]:
        found = [i for i in ids if parent.get(i) == node]
        found.sort(key=lambda i: (i not in needs_money, -pairs.get((node, i), 0.0)))
        found.sort(key=lambda i: order.get(i, len(ids)))
        return found

    nodes: list[_MapNode] = []

    def walk(node: int, column: int, row: int) -> int:
        nodes.append(_MapNode(node, column, row))
        last = row
        for position, child in enumerate(children(node)):
            last = walk(child, column + 1, row if position == 0 else last + 1)
        return last

    next_row = 0
    for root in sorted((i for i in ids if i not in parent), key=lambda i: i != start):
        next_row = walk(root, 0, next_row) + 1
    return nodes, parent


def _board_map(
    payout: models.Payout,
    moves: list[dict[str, Any]],
    bills: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    channels: dict[int, models.Channel],
    balances: dict[int, float],
    needs_money: set[int],
    order: dict[int, int],
) -> dict[str, Any]:
    start = payout.receiving_channel_id
    pairs: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for move in moves:
        if move["to_id"] is not None:
            pairs.setdefault((move["from_id"], move["to_id"]), []).append(move)
    ids = list(
        dict.fromkeys(
            [
                *([start] if start is not None else []),
                *(i for pair in pairs for i in pair),
                *(m["from_id"] for m in moves),
                *(b["channel"].id for b in bills),
            ]
        )
    )
    totals = {pair: sum(m["amount"] for m in found) for pair, found in pairs.items()}
    placed, parent = _map_layout(start, ids, totals, needs_money, order)
    step_of = {step["channel"].id: step["number"] for step in steps}
    siblings: dict[int, list[int]] = {}
    for node in placed:
        if node.channel_id in parent:
            siblings.setdefault(parent[node.channel_id], []).append(node.channel_id)

    def edge(pair: tuple[int, int]) -> dict[str, Any]:
        found = pairs[pair]
        sent = all(m["sent"] for m in found)
        return {
            "key": f"{pair[0]}-{pair[1]}",
            "source": channels[pair[0]],
            "target": channels[pair[1]],
            "amount": totals[pair],
            "sent": sent,
            "urgent": not sent and any(m["urgent"] for m in found),
            "moves": found,
        }

    nodes = []
    for node in placed:
        cid = node.channel_id
        above = parent.get(cid)
        leaves_root = above is None and cid not in parent.values()
        nodes.append(
            {
                "channel": channels[cid],
                "column": node.column,
                "row": node.row,
                "parent": above,
                "siblings": len(siblings.get(above, [])) if above is not None else 0,
                "net": balances.get(cid, 0.0),
                # What to send it: the transfer into it, or its balance.
                "pay_in": totals[(above, cid)] if above is not None else balances.get(cid, 0.0),
                "step": step_of.get(cid),
                "payday": float(payout.income_amount) if cid == start else 0.0,
                "also_from": [edge(p) for p in pairs if p[1] == cid and p[0] != above],
                "sends_to": [edge(p) for p in pairs if leaves_root and p[0] == cid],
                "bills": [b for b in bills if b["channel"].id == cid],
                "goals": [m for m in moves if m["from_id"] == cid and m["goal"] is not None],
            }
        )
    return {
        "nodes": nodes,
        "edges": [edge(pair) for pair in pairs],
        "tree": [edge((above, child)) for child, above in parent.items()],
        "goals": [m for m in moves if m["goal"] is not None],
        "columns": 1 + max((n.column for n in placed), default=0),
        "idle": [
            {"channel": c, "net": balances.get(c.id, 0.0)}
            for c in channels.values()
            if c.id not in ids
        ],
        "reordered": bool(order),
    }


def _board_view(
    db: Session,
    user_id: int,
    payout: models.Payout,
    ledger: BoardLedger,
    channels: list[models.Channel],
    templates: list[models.PayoutTemplate],
    today: date,
    symbol: str,
) -> dict[str, Any]:
    """Everything one payout's tab of the Cash Flow page renders."""
    by_id = {c.id: c for c in channels}
    month = (payout.date.year, payout.date.month)
    current_month = (today.year, today.month)
    following = _next_date_after(ledger.payouts, templates, payout.date)
    arrived = payout.date <= today
    past = following is not None and following <= today
    late = payout.date < today

    expenses = ledger.expenses.get(payout.id, [])
    paid_ids = _paid_expense_ids(db, user_id, *month)
    if month == current_month:
        paid_ids |= {
            e.id for e in expenses if isinstance(e, models.Expense) and expense_is_paid(e, today)
        }
    by_date = f"By {_short_date(payout.date)}"
    if payout.date == today:
        by_date = "Due today"
    due_chip = (f"Late · due {_short_date(payout.date)}", "red") if late else (by_date, "gold")
    bills = _board_bills(
        expenses,
        paid_ids,
        checkable=month <= current_month,
        past_month=month < current_month,
        overdue=past,
        due_chip=due_chip,
    )

    moves = _board_moves(db, user_id, payout, len(templates))
    edges: dict[int, set[int]] = {}
    for move in moves:
        if move["to_id"] is not None:
            edges.setdefault(move["from_id"], set()).add(move["to_id"])
    bill_channels = {b["channel"].id for b in bills}
    needs_money = {i for i in by_id if _feeds_bills(i, bill_channels, edges, set())}
    bills_by_channel: dict[int, list[dict[str, Any]]] = {}
    for bill in bills:
        bills_by_channel.setdefault(bill["channel"].id, []).append(bill)

    before = f"Before {_short_date(following)}" if following is not None else "No deadline"
    # Where each account's money goes next, goals included, in row order.
    onward: dict[int, list[str]] = {}
    for move in moves:
        name = move["goal"].name if move["goal"] is not None else by_id[move["to_id"]].name
        names = onward.setdefault(move["from_id"], [])
        if name not in names:
            names.append(name)
    for move in moves:
        move["source"] = by_id[move["from_id"]]
        move["target"] = by_id[move["to_id"]] if move["to_id"] is not None else None
        move["name"] = move["goal"].name if move["goal"] is not None else move["target"].name
        move["urgent"] = move["to_id"] in needs_money
        move["why"], move["why_warn"] = _why(move, by_id, bills_by_channel, onward, symbol)
        if move["sent"]:
            move["chip"] = ("Sent", "gray")
        elif move["urgent"]:
            move["chip"] = due_chip
        else:
            move["chip"] = (before, "gray")

    balances = ledger.balances.get(payout.id, [])
    balance_by_id = {c.id: net for c, net in balances}
    steps = _steps(moves, by_id)
    total = len(moves)
    sent = sum(m["sent"] for m in moves)
    unpaid = [b for b in bills if b["expense_id"] is not None and not b["paid"]]
    late_moves = sum(1 for m in moves if not m["sent"] and m["urgent"]) if late else 0

    income = _money(float(payout.income_amount), symbol)
    receiving = payout.receiving_channel.name if payout.receiving_channel else "your account"
    days = (payout.date - today).days
    urgent_line = ""
    tone = ""
    if past:
        eyebrow = "Past payout"
        line = (
            "All transfers were sent."
            if sent == total
            else f"{_plural(total - sent, 'transfer')} never marked sent."
        )
    elif payout.date == today:
        eyebrow, line, tone = (
            "Today is payday",
            f"{income} is in {receiving}. Work down the steps.",
            "payday",
        )
    elif arrived:
        eyebrow = f"Payday was {_plural(-days, 'day')} ago"
        line = "Finish the transfers that bills depend on first."
        if not late_moves:
            line = "Pay the bills below." if unpaid else "Finish the transfers that are left."
        late_parts = [
            _plural(count, word)
            for count, word in ((late_moves, "transfer"), (len(unpaid), "bill"))
            if count
        ]
        if late_parts:
            urgent_line = f"{' and '.join(late_parts)} past due"
            tone = "late"
        elif not total:
            line = "Nothing is left to do on this payout."
    else:
        eyebrow = "Coming payout"
        next_board = next((p for p in ledger.payouts if p.date > today), None)
        if next_board is not None and next_board.date == payout.date:
            eyebrow = f"Next payout · {'tomorrow' if days == 1 else f'in {days} days'}"
        line = f"{income} lands in {receiving}. Send your transfers that day."
    if total and sent == total and not past:
        left = f" {_plural(len(unpaid), 'bill')} left to pay." if unpaid else " Bills are paid too."
        line = "All transfers are sent." + left

    progress = f"{sent} of {_plural(total, 'transfer')} sent" if total else "No transfers yet"
    if unpaid and month >= current_month:
        progress += f" · {_plural(len(unpaid), 'bill')} {'overdue' if past else 'to pay'}"
    elif bills and not unpaid:
        progress += " · bills paid"

    if total and sent == total:
        state = "✓ All sent"
    elif total and days in (0, 1):
        state = f"{'Tomorrow' if days else 'Today'} · {total - sent} to send"
    elif total:
        state = f"{sent} of {total} sent"
    else:
        state = "No transfers"

    source = payout.receiving_channel
    short = (
        []
        if past or source is None
        else [(c, -net) for c, net in balances if round(net, 2) < 0 and c.id != source.id]
    )
    # The receiving account can't top itself up, so it gets its own warning.
    source_short = 0.0
    if not past and source is not None:
        source_short = max(0.0, -round(sum(net for c, net in balances if c.id == source.id), 2))
    top_ups = sum(1 for m in moves if m["top_up"] and not m["sent"])
    order = {
        p.channel_id: p.sort_order
        for p in _channel_placements_for_payout(db, payout.id, user_id)
        if p.sort_order is not None
    }
    return {
        "payout_id": payout.id,
        "title": ordinal_label(payout.payout_template.payout_day),
        "date": payout.date,
        "date_label": _long_date(payout.date),
        "receiving_channel": source,
        "state": state,
        "all_sent": bool(total) and sent == total,
        "eyebrow": eyebrow,
        "line": line,
        "urgent_line": urgent_line,
        "tone": tone,
        "pct": round(sent / total * 100) if total else 0,
        "progress": progress,
        "moves": moves,
        "steps": steps,
        "bills": bills,
        "bills_total": sum(b["amount"] for b in bills),
        "bills_left": f"{len(unpaid)} {'overdue' if past else 'to pay'}" if unpaid else "All paid",
        "short": short,
        "short_total": sum(amount for _, amount in short),
        "source_short": source_short,
        "top_ups": top_ups if not short else 0,
        "balance_rows": _balance_rows(payout, ledger, expenses, moves),
        "map": _board_map(payout, moves, bills, steps, by_id, balance_by_id, needs_money, order),
    }


def _balance_rows(
    payout: models.Payout,
    ledger: BoardLedger,
    expenses: list[models.Expense | models.OneTimeExpense],
    moves: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """ "After this payout": every channel this board moves or carries money
    in, lowest ending balance first."""
    carry_in = ledger.carry_in.get(payout.id, {})
    touched = {m["from_id"] for m in moves} | {m["to_id"] for m in moves}
    touched |= {e.channel_id for e in expenses}
    if payout.receiving_channel_id is not None and payout.income_amount:
        touched.add(payout.receiving_channel_id)
    rows = [
        {"channel": channel, "net": net}
        for channel, net in ledger.balances.get(payout.id, [])
        if channel.id in touched or carry_in.get(channel.id)
    ]
    return sorted(rows, key=lambda row: row["net"])


def _coming_up(
    views: dict[int, dict[str, Any]],
    ledger: BoardLedger,
    templates: list[models.PayoutTemplate],
    expenses: list[models.Expense],
    start: date,
    symbol: str,
) -> list[dict[str, Any]]:
    """The next three payout dates from `start`, without creating boards."""
    rows: list[dict[str, Any]] = []
    day: date | None = start
    while day is not None and len(rows) < 3:
        boards = [p for p in ledger.payouts if p.date == day]
        if boards:
            arriving = [(float(p.income_amount), p.receiving_channel) for p in boards]
        else:
            occurrence = next_payout_occurrence(templates, day)
            if occurrence is None:
                break
            arriving = [(float(t.income_amount), t.receiving_channel) for t in occurrence[0]]
        for index, (amount, channel) in enumerate(arriving):
            view = views.get(boards[index].id) if boards else None
            if boards and view is None:
                bill_count = len(ledger.expenses.get(boards[index].id, []))
                moves = 0
            elif view is not None:
                bill_count, moves = len(view["bills"]), len(view["moves"])
            else:
                ids = {t.id for t in next_payout_occurrence(templates, day)[0]}  # type: ignore[index]
                bill_count = sum(1 for e in expenses if e.payout_template_id in ids)
                moves = 0
            note = f"{_plural(bill_count, 'bill')} due"
            if moves:
                note = f"{_plural(moves, 'transfer')} · {note}"
            rows.append(
                {
                    "date_label": _long_date(day),
                    "what": _money(amount, symbol) + (f" to {channel.name}" if channel else ""),
                    "note": note,
                }
            )
        day = _next_date_after(ledger.payouts, templates, day)
    return rows[:3]


def cashflow_page_data(
    db: Session, user_id: int, year: int | None = None, month: int | None = None
) -> dict:
    """One tab per payout of the viewed month (default: the current one),
    creating any boards that don't exist yet. A month before the first board
    stays empty: a board there would add its income to every later balance."""
    user = get_user(db, user_id)
    symbol = currency_symbol_for(user)
    today = today_for(db, user_id)
    year, month = _viewed_month(year, month)
    target_year = year if year is not None else today.year
    target_month = month if month is not None else today.month
    boards = list_payouts(db, user_id)
    if not boards or (target_year, target_month) >= (boards[0].date.year, boards[0].date.month):
        ensure_payouts_for_month(db, user_id, target_year, target_month)
        db.commit()

    channels = list_channels(db, user_id)
    templates = list_payout_templates(db, user_id)
    ledger = _board_ledger(db, user_id)

    prev_year, prev_month = _shift_month(target_year, target_month, -1)
    next_year, next_month = _shift_month(target_year, target_month, 1)
    nav = {
        "year": target_year,
        "month": target_month,
        "prev_year": prev_year,
        "prev_month": prev_month,
        "next_year": next_year,
        "next_month": next_month,
        "is_current_month": (target_year, target_month) == (today.year, today.month),
    }

    payout_data = [
        _board_view(db, user_id, payout, ledger, channels, templates, today, symbol)
        for payout in ledger.payouts
        if (payout.date.year, payout.date.month) == (target_year, target_month)
    ]
    focus = _focus_payout(ledger.payouts, set(_unsent_counts(db, user_id)), today)
    selected = None
    if payout_data:
        ids = [d["payout_id"] for d in payout_data]
        selected = focus.id if focus is not None and focus.id in ids else ids[0]
    active = [e for e in list_expenses(db, user_id) if e.active]
    views = {d["payout_id"]: d for d in payout_data}
    start = focus.date if focus is not None else today
    return {
        "channels": channels,
        "goals": list_goals(db, user_id),
        "payout_data": payout_data,
        "selected_payout": selected,
        "coming_up": _coming_up(views, ledger, templates, active, start, symbol),
        "has_payout_templates": bool(templates),
        "nav": nav,
        # Page-level: "empty" means no transfers anywhere yet.
        "show_nudge": needs_nudge(
            db, user_id, "cashflow", is_empty=not _has_any_transfers(db, user_id)
        ),
        "show_payout_notice": user is not None and user.needs_payout_review,
    }


def set_move_sent(
    db: Session,
    model: type[models.Transfer] | type[models.GoalContribution],
    row_id: int,
    user_id: int,
    sent: bool,
) -> int:
    """Ticks a transfer or goal funding off. Returns its board."""
    row = _owned(db, model, row_id, user_id)
    if row is None:
        raise OwnershipError("Transfer not found.")
    row.sent = sent
    db.commit()
    payout_id: int = row.payout_id
    return payout_id


def set_step_sent(db: Session, payout_id: int, channel_id: int, user_id: int) -> None:
    """ "Mark all sent": everything one account sends on one board."""
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    _require_owned(db, models.Channel, channel_id, user_id, "Channel")
    for transfer in _transfers_for_payout(db, payout_id, user_id):
        if transfer.from_channel_id == channel_id:
            transfer.sent = True
    for contribution in _goal_contributions_for_payout(db, payout_id, user_id):
        if contribution.channel_id == channel_id:
            contribution.sent = True
    db.commit()


def add_top_ups(db: Session, payout_id: int, user_id: int) -> None:
    """Sends each account that would end short what it needs from the board's
    receiving account."""
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    source = _owned(db, models.Payout, payout_id, user_id).receiving_channel_id
    if source is None:
        return
    for channel, net in channel_balances(db, payout_id, user_id):
        if channel.id != source and round(net, 2) < 0:
            amount = min(round(-net, 2), schemas.MAX_MONEY)
            db.add(
                models.Transfer(
                    payout_id=payout_id,
                    from_channel_id=source,
                    to_channel_id=channel.id,
                    amount=amount,
                    top_up=True,
                    user_id=user_id,
                )
            )
    db.commit()


def remove_top_ups(db: Session, payout_id: int, user_id: int) -> None:
    """Undo for add_top_ups; a top-up already marked sent is kept."""
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    for transfer in _transfers_for_payout(db, payout_id, user_id):
        if transfer.top_up and not transfer.sent:
            db.delete(transfer)
    db.commit()


def set_bill_paid(db: Session, payout_id: int, expense_id: int, user_id: int, paid: bool) -> None:
    """The Pay bills checklist: marks the bill for the board's own month."""
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    _require_owned(db, models.Expense, expense_id, user_id, "Expense")
    payout = _owned(db, models.Payout, payout_id, user_id)
    today = today_for(db, user_id)
    year, month = payout.date.year, payout.date.month
    if (year, month) == (today.year, today.month):
        set_expense_paid(db, expense_id, user_id, paid)
        return
    if (year, month) > (today.year, today.month):
        return
    record = db.scalar(
        select(models.ExpensePayment).where(
            models.ExpensePayment.expense_id == expense_id,
            models.ExpensePayment.year == year,
            models.ExpensePayment.month == month,
        )
    )
    if paid and record is None:
        db.add(
            models.ExpensePayment(expense_id=expense_id, year=year, month=month, user_id=user_id)
        )
    elif not paid and record is not None:
        db.delete(record)
    db.commit()


def set_map_order(db: Session, payout_id: int, channel_ids: list[int], user_id: int) -> None:
    """Saves the order of some accounts that sit side by side on the map."""
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    for channel_id in channel_ids:
        _require_owned(db, models.Channel, channel_id, user_id, "Channel")
    existing = {p.channel_id: p for p in _channel_placements_for_payout(db, payout_id, user_id)}
    for position, channel_id in enumerate(dict.fromkeys(channel_ids)):
        placement = existing.get(channel_id)
        if placement is None:
            placement = models.ChannelPlacement(
                payout_id=payout_id, channel_id=channel_id, x=0, y=0, user_id=user_id
            )
            db.add(placement)
        placement.sort_order = position
    db.commit()


def reset_map_order(db: Session, payout_id: int, user_id: int) -> None:
    _require_owned(db, models.Payout, payout_id, user_id, "Payout")
    for placement in _channel_placements_for_payout(db, payout_id, user_id):
        placement.sort_order = None
    db.commit()


def dismiss_payout_notice(db: Session, user: models.User) -> None:
    user.needs_payout_review = False
    db.commit()


# --- Calendar -----------------------------------------------------------------


class UnsavedPayout(NamedTuple):
    """An expected payout shown on the Calendar that isn't stored as a board."""

    date: date
    income_amount: float
    receiving_channel: models.Channel | None
    payout_template: models.PayoutTemplate


# Payouts and expenses together; a day with more shows "…" with the full list.
CALENDAR_CELL_MAX_ENTRIES = 3

BillStatus = Literal["overdue", "due", "norecord", "once", "paid"]

# The order within a day: what still needs paying comes first, so it's the
# last to be pushed out of the cell into "…".
_BILL_STATUS_ORDER: dict[BillStatus, int] = {
    "overdue": 0,
    "due": 1,
    "norecord": 2,
    "once": 3,
    "paid": 4,
}


class CalendarBill(NamedTuple):
    """One expense plotted on one day, recurring or one-time."""

    name: str
    amount: float
    channel: models.Channel
    status: BillStatus


def _bill_status(
    expense: models.Expense, day: date, today: date, paid_months: set[tuple[int, int, int]]
) -> BillStatus:
    """How a recurring bill reads on `day`. A past month with no payment record
    is neutral: it may have been paid before records were kept."""
    month, this_month = (day.year, day.month), (today.year, today.month)
    if month == this_month:
        if expense_is_paid(expense, today):
            return "paid"
        return "overdue" if day < today else "due"
    if (expense.id, *month) in paid_months:
        return "paid"
    return "due" if month > this_month else "norecord"


def _calendar_day_entry(
    day: date,
    bills_by_day: dict[int, list[models.Expense]],
    payouts_by_date: dict[date, list[models.Payout | UnsavedPayout]],
    one_time_by_date: dict[date, list[models.OneTimeExpense]],
    paid_months: set[tuple[int, int, int]],
    today: date,
) -> dict[str, Any]:
    """One calendar-grid day cell's (or the day-detail panel's) expenses and
    payouts -- shared so the grid and the day-detail panel can't drift out
    of sync. A recurring bill due past the month's end lands on its last day."""
    last_day = calendar.monthrange(day.year, day.month)[1]
    due_days = range(day.day, 32) if day.day == last_day else range(day.day, day.day + 1)
    bills = [
        CalendarBill(e.name, float(e.amount), e.channel, _bill_status(e, day, today, paid_months))
        for due_day in due_days
        for e in bills_by_day.get(due_day, [])
        if _bill_has_started(e, day.year, day.month)
    ]
    bills += [
        CalendarBill(e.name, float(e.amount), e.channel, "once")
        for e in one_time_by_date.get(day, [])
    ]
    bills.sort(key=lambda b: _BILL_STATUS_ORDER[b.status])
    payouts = list(payouts_by_date.get(day, []))
    visible_payouts = payouts[:CALENDAR_CELL_MAX_ENTRIES]
    return {
        "date": day,
        "is_today": day == today,
        "bills": bills,
        "payouts": payouts,
        "visible_payouts": visible_payouts,
        "visible_bills": bills[: CALENDAR_CELL_MAX_ENTRIES - len(visible_payouts)],
        "entry_count": len(payouts) + len(bills),
        "has_more": len(payouts) + len(bills) > CALENDAR_CELL_MAX_ENTRIES,
    }


def _calendar_one_time(
    db: Session, user_id: int, start: date, end: date
) -> dict[date, list[models.OneTimeExpense]]:
    stmt = (
        select(models.OneTimeExpense)
        .where(
            models.OneTimeExpense.user_id == user_id,
            models.OneTimeExpense.date >= start,
            models.OneTimeExpense.date <= end,
        )
        .order_by(models.OneTimeExpense.id)
    )
    by_date: dict[date, list[models.OneTimeExpense]] = {}
    for expense in db.scalars(stmt):
        by_date.setdefault(expense.date, []).append(expense)
    return by_date


def _paid_months(db: Session, user_id: int) -> set[tuple[int, int, int]]:
    """Every (expense id, year, month) marked paid among the user's expenses."""
    stmt = (
        select(
            models.ExpensePayment.expense_id,
            models.ExpensePayment.year,
            models.ExpensePayment.month,
        )
        .join(models.Expense, models.Expense.id == models.ExpensePayment.expense_id)
        .where(models.Expense.user_id == user_id)
    )
    return {(expense_id, year, month) for expense_id, year, month in db.execute(stmt)}


def _calendar_month_payouts(
    db: Session, user_id: int, year: int, month: int, today: date
) -> list[UnsavedPayout]:
    """Creates the month's missing boards, except for a month with no board at
    all that's in the past or before the latest board: saving one there would
    add a skipped month to the balance chain just by looking at it. Those are
    returned unsaved instead."""
    payouts = list_payouts(db, user_id)
    board_months = {(p.date.year, p.date.month) for p in payouts}
    latest = max([(today.year, today.month), *board_months])
    if (year, month) in board_months or (year, month) >= latest:
        ensure_payouts_for_month(db, user_id, year, month)
        return []
    starts = template_starts(db, user_id)
    expected = (
        UnsavedPayout(
            clamp_day_to_month(t.payout_day, year, month),
            float(t.income_amount),
            t.receiving_channel,
            t,
        )
        for t in list_payout_templates(db, user_id)
    )
    return [u for u in expected if u.date >= starts.get(u.payout_template.id, u.date)]


def calendar_page_data(
    db: Session,
    user_id: int,
    year: int | None = None,
    month: int | None = None,
    selected_date: date | None = None,
) -> dict:
    """New top-level Calendar section (#241): a month grid surfacing, per
    day, which recurring Expense bills are due (paid or not), which one-time
    expenses are dated that day and which Payouts are
    expected (and in which channel), plus a day-detail panel for a closer
    look at one selected day.

    Mirrors `cashflow_page_data`'s month-nav shape exactly (`nav` dict, same
    `_shift_month`/today-default resolution). `ensure_payouts_for_month` is
    called for the viewed month *and* its immediate neighbors, since the
    grid's leading/trailing filler weeks show adjacent-month days too, and
    those days' own real `Payout` rows should still be visible rather than
    silently missing just because they fall outside the viewed month.

    `selected_date` defaults to today if it's in the viewed month, else the
    1st of the viewed month -- the same day the day-detail panel shows on a
    plain `GET /calendar` before any day is clicked."""
    today = today_for(db, user_id)
    year, month = _viewed_month(year, month)
    target_year = year if year is not None else today.year
    target_month = month if month is not None else today.month

    prev_year, prev_month = _shift_month(target_year, target_month, -1)
    next_year, next_month = _shift_month(target_year, target_month, 1)
    unsaved: list[UnsavedPayout] = []
    for ensure_year, ensure_month in (
        (prev_year, prev_month),
        (target_year, target_month),
        (next_year, next_month),
    ):
        unsaved += _calendar_month_payouts(db, user_id, ensure_year, ensure_month, today)
    db.commit()

    nav = {
        "year": target_year,
        "month": target_month,
        "prev_year": prev_year,
        "prev_month": prev_month,
        "next_year": next_year,
        "next_month": next_month,
        "is_current_month": (target_year, target_month) == (today.year, today.month),
    }

    first_of_month = date(target_year, target_month, 1)
    last_day = calendar.monthrange(target_year, target_month)[1]
    last_of_month = date(target_year, target_month, last_day)
    # Sunday-first week, matching the approved mockup's Sun..Sat header row --
    # date.weekday() is Monday=0..Sunday=6, shifted so Sunday=0 instead.
    grid_start = first_of_month - timedelta(days=(first_of_month.weekday() + 1) % 7)
    grid_end = last_of_month + timedelta(days=6 - (last_of_month.weekday() + 1) % 7)

    bills_by_day: dict[int, list[models.Expense]] = {}
    for expense in list_expenses(db, user_id):
        if expense.active and expense.due_day is not None:
            bills_by_day.setdefault(expense.due_day, []).append(expense)

    payouts = db.scalars(
        select(models.Payout)
        .where(
            models.Payout.user_id == user_id,
            models.Payout.date >= grid_start,
            models.Payout.date <= grid_end,
        )
        .order_by(models.Payout.date)
    )
    payouts_by_date: dict[date, list[models.Payout | UnsavedPayout]] = {}
    for payout in [*payouts, *unsaved]:
        payouts_by_date.setdefault(payout.date, []).append(payout)

    one_time_by_date = _calendar_one_time(db, user_id, grid_start, grid_end)
    paid_months = _paid_months(db, user_id)

    weeks: list[list[dict[str, Any]]] = []
    cursor = grid_start
    while cursor <= grid_end:
        week = []
        for _ in range(7):
            entry = _calendar_day_entry(
                cursor, bills_by_day, payouts_by_date, one_time_by_date, paid_months, today
            )
            entry["is_month"] = cursor.year == target_year and cursor.month == target_month
            week.append(entry)
            cursor += timedelta(days=1)
        weeks.append(week)

    if selected_date is None or not schemas.MIN_DATE <= selected_date <= schemas.MAX_DATE:
        selected_date = today if nav["is_current_month"] else first_of_month
    # A selected day can lie outside the months handled above (e.g. a stale
    # query param), so its month is handled the same way.
    selected_unsaved = _calendar_month_payouts(
        db, user_id, selected_date.year, selected_date.month, today
    )
    db.commit()
    selected_payouts: list[models.Payout | UnsavedPayout] = [
        *db.scalars(
            select(models.Payout).where(
                models.Payout.user_id == user_id, models.Payout.date == selected_date
            )
        ),
        *(p for p in selected_unsaved if p.date == selected_date),
    ]
    selected = _calendar_day_entry(
        selected_date,
        bills_by_day,
        {selected_date: selected_payouts},
        _calendar_one_time(db, user_id, selected_date, selected_date),
        paid_months,
        today,
    )
    selected["label"] = (
        f"{calendar.month_name[selected_date.month]} {selected_date.day}, {selected_date.year}"
    )

    return {
        "nav": nav,
        "weeks": weeks,
        "selected": selected,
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
    # Boards, and everything anchored to them.
    models.Payout,
    models.ChannelPlacement,
    models.GoalPlacement,
    models.GoalContribution,
    models.Expense,
    models.ExpensePayment,
    models.OneTimeExpense,
    models.ExpenseCategory,
    models.Transfer,
    models.Goal,
    models.CreditLine,
    models.Asset,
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


def _delete_andy_rows(db: Session, user_id: int) -> None:
    """Runs before the channels go: a preference is only tied to its channel."""
    channels = select(models.Channel.id).where(models.Channel.user_id == user_id)
    db.query(models.AndyChannelPref).filter(models.AndyChannelPref.channel_id.in_(channels)).delete(
        synchronize_session=False
    )
    db.query(models.AndySettings).filter_by(user_id=user_id).delete()
    db.query(models.AndyUsage).filter_by(user_id=user_id).delete()


def delete_user_and_data(db: Session, user_id: int) -> None:
    """Delete a user and every row they own, in FK-dependency order (children
    before parents -- there's no ON DELETE CASCADE at the DB level, FKs
    default to RESTRICT, so deleting parents first would fail). There was
    previously no way to do this at all, CLI or otherwise -- see issue #65."""
    _delete_andy_rows(db, user_id)
    for model in (
        # The first five reference Payout; it and Expense reference
        # PayoutTemplate.
        models.GoalContribution,
        models.ChannelPlacement,
        models.GoalPlacement,
        models.Transfer,
        # References Expense.
        models.ExpensePayment,
        models.Expense,
        models.OneTimeExpense,
        models.Payout,
        # Must come after Expense/OneTimeExpense -- both reference it via
        # category_id, so deleting it first would hit the same FK RESTRICT
        # violation this whole child-before-parent ordering exists to avoid.
        models.ExpenseCategory,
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


def reset_user_data(db: Session, user_id: int) -> None:
    """Wipe every row a user owns -- same FK-dependency ordering as
    delete_user_and_data() above, minus its two trailing deletes
    (OAuthIdentity, User) -- so the account itself and its linked login
    identities survive and the user stays signed in. Self-service
    equivalent of delete_user_and_data(), see issue #239."""
    _delete_andy_rows(db, user_id)
    for model in (
        models.GoalContribution,
        models.ChannelPlacement,
        models.GoalPlacement,
        models.Transfer,
        models.ExpensePayment,
        models.Expense,
        models.OneTimeExpense,
        models.Payout,
        models.ExpenseCategory,
        models.Goal,
        models.CreditLine,
        models.Asset,
        models.PayoutTemplate,
        models.Channel,
    ):
        db.query(model).filter_by(user_id=user_id).delete()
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


# --- Andy ---------------------------------------------------------------


def spending_prefs(db: Session, user_id: int) -> dict[int, bool]:
    """The user's own "counts as spending money" choices, by channel id."""
    stmt = (
        select(models.AndyChannelPref)
        .join(models.Channel, models.Channel.id == models.AndyChannelPref.channel_id)
        .where(models.Channel.user_id == user_id)
    )
    return {p.channel_id: p.counts_as_spending for p in db.scalars(stmt)}


def andy_settings(db: Session, user_id: int) -> models.AndySettings | None:
    return db.get(models.AndySettings, user_id)


def _own_andy_settings(db: Session, user_id: int) -> models.AndySettings:
    settings = andy_settings(db, user_id)
    if settings is None:
        settings = models.AndySettings(user_id=user_id)
        db.add(settings)
    return settings


def andy_persona(db: Session, user_id: int) -> str:
    settings = andy_settings(db, user_id)
    return settings.persona if settings else "straight"


def set_andy_persona(db: Session, user_id: int, persona: str, note: str | None = None) -> None:
    """`note` None leaves the saved free text alone."""
    settings = _own_andy_settings(db, user_id)
    settings.persona = persona
    if note is not None:
        settings.note = note
    db.commit()


def agree_to_andy_chat(db: Session, user_id: int) -> None:
    settings = _own_andy_settings(db, user_id)
    if settings.consented_at is None:
        settings.consented_at = clock.utcnow()
    db.commit()


def andy_messages_used(db: Session, user_id: int, day: date) -> int:
    usage = db.get(models.AndyUsage, (user_id, day))
    return usage.requests if usage else 0


def claim_andy_message(db: Session, user_id: int, day: date, limit: int) -> bool:
    """Counts one message against the day before it is sent. False at the limit.
    The count goes up in one statement, so two at once can't both get the last."""
    usage = models.AndyUsage
    if db.get(usage, (user_id, day)) is None:
        db.add(usage(user_id=user_id, day=day))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    claimed = (
        db.query(usage)
        .filter(usage.user_id == user_id, usage.day == day, usage.requests < limit)
        .update({usage.requests: usage.requests + 1}, synchronize_session=False)
    )
    db.commit()
    return claimed == 1


def add_andy_tokens(
    db: Session, user_id: int, day: date, input_tokens: int, output_tokens: int
) -> None:
    usage = models.AndyUsage
    db.query(usage).filter(usage.user_id == user_id, usage.day == day).update(
        {
            usage.input_tokens: usage.input_tokens + input_tokens,
            usage.output_tokens: usage.output_tokens + output_tokens,
        },
        synchronize_session=False,
    )
    db.commit()


def set_spending_channels(db: Session, user_id: int, channel_ids: set[int]) -> None:
    """Saves which of the user's accounts count as spending money. An id that
    isn't theirs raises OwnershipError; cards never count and get no row."""
    for channel_id in channel_ids:
        _require_owned(db, models.Channel, channel_id, user_id, "channel")
    for channel in list_channels(db, user_id):
        if channel.channel_type == "Credit Card":
            continue
        pref = db.get(models.AndyChannelPref, channel.id)
        if pref is None:
            pref = models.AndyChannelPref(channel_id=channel.id)
            db.add(pref)
        pref.counts_as_spending = channel.id in channel_ids
    db.commit()
