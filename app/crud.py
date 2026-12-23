import calendar
import json
import logging
import math
import re
import secrets
import string
import zoneinfo
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, NamedTuple

from sqlalchemy import and_, func, or_, select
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


def month_label(year: int, month: int) -> str:
    """Human display label for a CashFlowMonth, e.g. "December 2026"."""
    return f"{calendar.month_name[month]} {year}"


def _most_recent_cash_flow_month_id(db: Session, user_id: int | None) -> int | None:
    """The most recent CashFlowMonth (by (year, month)) the given user has,
    or None if they have none yet (a brand new user with no payout
    templates/one-time expenses). See `_current_cash_flow_month_id` for the
    "there must be one" variant used by mutation helpers."""
    return db.scalar(
        select(models.CashFlowMonth.id)
        .where(models.CashFlowMonth.user_id == user_id)
        .order_by(models.CashFlowMonth.year.desc(), models.CashFlowMonth.month.desc())
        .limit(1)
    )


def _current_cash_flow_month_id(db: Session, user_id: int | None) -> int:
    """The one CashFlowMonth cashflow_page_data currently shows -- most
    recent by (year, month). Ownership of whatever payout_template_id a
    caller passed is still checked by that caller separately (via
    `_require_owned`/`_owned` on `models.PayoutTemplate`); this doesn't vary
    by which template was referenced, since every template now shares one
    combined month (#240 phase 5a). Used wherever code used to resolve
    `_payout_id_for_payout_template` for one of the 5 models anchored to a
    CashFlowMonth (OneTimeExpense is the exception -- it derives its own
    month straight from its `date`, see `_get_or_create_cash_flow_month`).

    Only reachable once at least one PayoutTemplate exists for this user --
    `create_payout_template` always ensures a CashFlowMonth exists for its
    paired Payout, so a caller that already validated an owned
    payout_template_id is guaranteed one exists here too."""
    cash_flow_month_id = _most_recent_cash_flow_month_id(db, user_id)
    if cash_flow_month_id is None:
        raise OwnershipError("No cash flow month exists yet.")  # should be unreachable
    return cash_flow_month_id


def _get_or_create_cash_flow_month(
    db: Session, user_id: int | None, year: int, month: int
) -> models.CashFlowMonth:
    """Get-or-create for a (user, year, month) triple -- no copy-forward/
    lazy-generation logic yet (that's #240 phase 5b). Flushes (not commits)
    so a freshly created row's `id` is available to the caller's own
    in-progress transaction without ending it early."""
    cash_flow_month = db.scalar(
        select(models.CashFlowMonth).where(
            models.CashFlowMonth.user_id == user_id,
            models.CashFlowMonth.year == year,
            models.CashFlowMonth.month == month,
        )
    )
    if cash_flow_month is None:
        cash_flow_month = models.CashFlowMonth(user_id=user_id, year=year, month=month)
        db.add(cash_flow_month)
        db.flush()
    return cash_flow_month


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


def _channel_placements_for_month(
    db: Session, cash_flow_month_id: int, user_id: int | None
) -> list[models.ChannelPlacement]:
    stmt = select(models.ChannelPlacement).where(
        models.ChannelPlacement.cash_flow_month_id == cash_flow_month_id,
        models.ChannelPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_channel_placements(
    db: Session, payout_template_id: int, user_id: int
) -> list[models.ChannelPlacement]:
    # payout_template_id kept in the signature for API-shape compatibility
    # (see _current_cash_flow_month_id's docstring) -- every template now
    # shares the one combined month, so it no longer determines the result.
    return _channel_placements_for_month(db, _current_cash_flow_month_id(db, user_id), user_id)


def place_channel(
    db: Session, cash_flow_month_id: int, channel_id: int, x: float, y: float, user_id: int
) -> models.ChannelPlacement:
    """`cash_flow_month_id` is the real, checked ownership boundary now
    (#240 phase 5b) -- it's the month whose canvas is actually being edited,
    not a stand-in payout template that no longer determines anything (see
    the pre-5b history of this function for that interim shape)."""
    _require_owned(db, models.CashFlowMonth, cash_flow_month_id, user_id, "Cash flow month")
    _require_owned(db, models.Channel, channel_id, user_id, "Channel")
    placement = db.scalar(
        select(models.ChannelPlacement).where(
            models.ChannelPlacement.cash_flow_month_id == cash_flow_month_id,
            models.ChannelPlacement.channel_id == channel_id,
            models.ChannelPlacement.user_id == user_id,
        )
    )
    if placement is None:
        placement = models.ChannelPlacement(
            cash_flow_month_id=cash_flow_month_id, channel_id=channel_id, x=x, y=y, user_id=user_id
        )
        db.add(placement)
    else:
        placement.x = x
        placement.y = y
    db.commit()
    db.refresh(placement)
    return placement


def remove_channel_placement(
    db: Session, cash_flow_month_id: int, channel_id: int, user_id: int
) -> None:
    placement = db.scalar(
        select(models.ChannelPlacement).where(
            models.ChannelPlacement.cash_flow_month_id == cash_flow_month_id,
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
    # Every PayoutTemplate still needs its own paired, 1:1 Payout row (see
    # Payout's docstring) -- its `date` is what feeds this month's combined
    # CashFlowMonth below and _all_channel_balances' income grouping.
    occurrence = _most_recent_monthly_occurrence(data.payout_day, datetime.now(UTC).date())
    db.add(
        models.Payout(
            user_id=user_id,
            payout_template_id=payout_template.id,
            date=occurrence,
            income_amount=data.income_amount,
            receiving_channel_id=data.receiving_channel_id,
        )
    )
    # Ensure a CashFlowMonth exists for this Payout's (year, month) -- #240
    # phase 5a's minimal get-or-create, no copy-forward logic yet (that's
    # phase 5b). Every one of the 5 re-anchored models resolves to this one
    # shared month via `_current_cash_flow_month_id` rather than to this
    # specific template, so the month must exist before any of those can.
    _get_or_create_cash_flow_month(db, user_id, occurrence.year, occurrence.month)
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
    """Deleting a payout template is unconditional as of #240 phase 5a --
    OneTimeExpense/Transfer/GoalContribution/ChannelPlacement/GoalPlacement
    anchor to a shared CashFlowMonth now, not to this template's own Payout,
    so none of them (nor the now-removed ClosedCycle subsystem) can be "in
    use" by this specific template any more; deleting it never orphans or
    double-deletes another user-visible row."""
    payout_template = _owned(db, models.PayoutTemplate, payout_template_id, user_id)
    if payout_template is None:
        return

    # The template's paired Payout row (see create_payout_template) has no
    # cascade on its own payout_template_id FK, so it must go before the
    # PayoutTemplate itself or this hits an unhandled IntegrityError. Nothing
    # else references a Payout row any more (see module docstring above), so
    # this is safe unconditionally.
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


def expense_is_paid(expense: models.Expense, today: date) -> bool:
    """True only if this expense was marked paid for the real calendar month
    `today` falls in -- marking it paid doesn't persist past a month
    boundary, so there's nothing to manually reset (#236). `today` is a
    parameter (not computed inside this function) so callers can pass a
    single, consistent `date.today()` for a whole request/render."""
    return expense.paid_year == today.year and expense.paid_month == today.month


def set_expense_paid(db: Session, expense_id: int, user_id: int, paid: bool) -> None:
    """Marks/unmarks an expense paid for the current real calendar month --
    see Expense.paid_year/paid_month's docstring and crud.expense_is_paid
    for why this auto-resets at the next month boundary with no manual
    uncheck needed (#236, reversing #85's original design)."""
    expense = _owned(db, models.Expense, expense_id, user_id)
    if expense is None:
        raise OwnershipError("Expense not found.")
    if paid:
        today = datetime.now(UTC).date()
        expense.paid_year = today.year
        expense.paid_month = today.month
    else:
        expense.paid_year = None
        expense.paid_month = None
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
    # This expense's target month comes purely from its own `date` (see
    # models.OneTimeExpense's docstring) -- #240 phase 5b drops the
    # vestigial, ownership-only `cycle_id` form field/schema field entirely,
    # since there's no payout/cycle selection left to make.
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    cash_flow_month = _get_or_create_cash_flow_month(db, user_id, data.date.year, data.date.month)
    expense = models.OneTimeExpense(
        **data.model_dump(), cash_flow_month_id=cash_flow_month.id, user_id=user_id
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense


def update_one_time_expense(
    db: Session, expense_id: int, data: schemas.OneTimeExpenseUpdate, user_id: int
) -> models.OneTimeExpense | None:
    # See create_one_time_expense's comment -- there's no cycle_id any more.
    _require_owned(db, models.Channel, data.channel_id, user_id, "Channel")
    _require_owned(db, models.ExpenseCategory, data.category_id, user_id, "Category")
    expense = _owned(db, models.OneTimeExpense, expense_id, user_id)
    if expense is not None:
        cash_flow_month = _get_or_create_cash_flow_month(
            db, user_id, data.date.year, data.date.month
        )
        expense.name = data.name
        expense.amount = data.amount
        expense.cash_flow_month_id = cash_flow_month.id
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


def _transfers_for_month(
    db: Session, cash_flow_month_id: int, user_id: int
) -> list[models.Transfer]:
    stmt = (
        select(models.Transfer)
        .where(
            models.Transfer.cash_flow_month_id == cash_flow_month_id,
            models.Transfer.user_id == user_id,
        )
        .order_by(models.Transfer.id)
    )
    return list(db.scalars(stmt))


def list_transfers(db: Session, payout_template_id: int, user_id: int) -> list[models.Transfer]:
    # payout_template_id kept for API-shape compatibility -- see
    # _current_cash_flow_month_id's docstring.
    return _transfers_for_month(db, _current_cash_flow_month_id(db, user_id), user_id)


def list_all_transfers(db: Session, user_id: int) -> list[models.Transfer]:
    stmt = (
        select(models.Transfer)
        .where(models.Transfer.user_id == user_id)
        .order_by(models.Transfer.cash_flow_month_id, models.Transfer.id)
    )
    return list(db.scalars(stmt))


def create_transfer(db: Session, data: schemas.TransferCreate, user_id: int) -> models.Transfer:
    """`data.cash_flow_month_id` is the real, checked ownership boundary now
    (#240 phase 5b) -- the month this transfer is actually being added to,
    not a stand-in payout template (see place_channel's docstring for the
    same shape change elsewhere)."""
    _require_owned(db, models.CashFlowMonth, data.cash_flow_month_id, user_id, "Cash flow month")
    _require_owned(db, models.Channel, data.from_channel_id, user_id, "From channel")
    _require_owned(db, models.Channel, data.to_channel_id, user_id, "To channel")
    transfer = models.Transfer(
        cash_flow_month_id=data.cash_flow_month_id,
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


def delete_transfer(db: Session, transfer_id: int, user_id: int) -> None:
    _delete_owned(db, models.Transfer, transfer_id, user_id)


# --- Goal contributions -------------------------------------------------------


def _goal_contributions_for_month(
    db: Session, cash_flow_month_id: int, user_id: int | None
) -> list[models.GoalContribution]:
    stmt = select(models.GoalContribution).where(
        models.GoalContribution.cash_flow_month_id == cash_flow_month_id,
        models.GoalContribution.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_goal_contributions(
    db: Session, payout_template_id: int, user_id: int | None
) -> list[models.GoalContribution]:
    # payout_template_id kept for API-shape compatibility -- see
    # _current_cash_flow_month_id's docstring.
    return _goal_contributions_for_month(db, _current_cash_flow_month_id(db, user_id), user_id)


def _recompute_goal_allocated(db: Session, goal_id: int, user_id: int | None) -> None:
    """Re-derives Goal.allocated from starting_allocated + contributions
    whenever a GoalContribution is added/edited/deleted. update_goal (#238)
    lets a user edit allocated directly too, but it does so by re-solving
    starting_allocated for the new value rather than calling this -- so the
    two stay consistent with each other without this function needing to
    know about that path."""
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
    payload.pop("cycle_id")
    contribution = models.GoalContribution(
        **payload,
        cash_flow_month_id=_current_cash_flow_month_id(db, user_id),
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
    db: Session, cash_flow_month_id: int, data: schemas.CanvasSaveIn, user_id: int | None
) -> str | None:
    """Replace `cash_flow_month_id`'s placements/transfers/goal
    contributions (shared by every PayoutTemplate whose Payout lands in that
    month, see CashFlowMonth) to match a client's staged canvas edits, in
    one transaction. `cash_flow_month_id` is the real, checked ownership
    boundary (#240 phase 5b) -- the month actually being edited, not a
    stand-in payout template that no longer determines anything. Returns an
    error message (making no changes) if any placed node has no connection,
    else None."""
    _require_owned(db, models.CashFlowMonth, cash_flow_month_id, user_id, "Cash flow month")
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

    affected_goal_ids = {
        c.goal_id for c in _goal_contributions_for_month(db, cash_flow_month_id, user_id)
    } | connected_goal_ids

    channel_positions, goal_positions = _layered_canvas_positions(
        sorted(placed_channel_ids), sorted(placed_goal_ids), data.transfers, data.goal_contributions
    )

    db.query(models.ChannelPlacement).filter_by(
        cash_flow_month_id=cash_flow_month_id, user_id=user_id
    ).delete()
    db.query(models.GoalPlacement).filter_by(
        cash_flow_month_id=cash_flow_month_id, user_id=user_id
    ).delete()
    db.query(models.Transfer).filter_by(
        cash_flow_month_id=cash_flow_month_id, user_id=user_id
    ).delete()
    db.query(models.GoalContribution).filter_by(
        cash_flow_month_id=cash_flow_month_id, user_id=user_id
    ).delete()

    for channel_placement in data.channel_placements:
        x, y = channel_positions[channel_placement.channel_id]
        db.add(
            models.ChannelPlacement(
                cash_flow_month_id=cash_flow_month_id,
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
                cash_flow_month_id=cash_flow_month_id,
                goal_id=goal_placement.goal_id,
                x=x,
                y=y,
                user_id=user_id,
            )
        )
    for transfer in data.transfers:
        db.add(
            models.Transfer(
                cash_flow_month_id=cash_flow_month_id,
                from_channel_id=transfer.from_channel_id,
                to_channel_id=transfer.to_channel_id,
                amount=transfer.amount,
                user_id=user_id,
            )
        )
    for contribution in data.goal_contributions:
        db.add(
            models.GoalContribution(
                cash_flow_month_id=cash_flow_month_id,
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
    db: Session, cash_flow_month_id: int, data: schemas.CanvasSaveIn, user_id: int
) -> schemas.CanvasPreviewOut:
    """Compute channel balances and goal-contribution totals as if `data`'s
    transfers/goal contributions were `cash_flow_month_id`'s saved state,
    without writing anything to the database. Everything else that feeds a
    balance -- expenses, every template's income dated into this month, and
    carry-in from the prior month in the chain -- is real, persisted data,
    since none of that is affected by edits still staged on this month's
    canvas. `cash_flow_month_id` is the real, checked ownership boundary
    (#240 phase 5b) -- see save_canvas's docstring."""
    _require_owned(db, models.CashFlowMonth, cash_flow_month_id, user_id, "Cash flow month")
    for transfer in data.transfers:
        _require_owned(db, models.Channel, transfer.from_channel_id, user_id, "From channel")
        _require_owned(db, models.Channel, transfer.to_channel_id, user_id, "To channel")
    for contribution in data.goal_contributions:
        _require_owned(db, models.Channel, contribution.channel_id, user_id, "Channel")
        _require_owned(db, models.Goal, contribution.goal_id, user_id, "Goal")

    carry_in = _carry_in_for_cash_flow_month(db, cash_flow_month_id, user_id)
    channels = list_channels(db, user_id)
    cash_flow_month = db.get(models.CashFlowMonth, cash_flow_month_id)
    income_by_channel = (
        _income_by_channel_for_month(db, cash_flow_month, user_id)
        if cash_flow_month is not None
        else {}
    )
    # Recurring Expense no longer ties to one PayoutTemplate (#240 phase 4)
    # and `carry_in` above already has every active one subtracted exactly
    # once (see _all_channel_balances) -- re-applying them here would double
    # -count. Only this month's own one-time expenses need adding on top.
    expenses: list[models.OneTimeExpense] = [
        e for e in list_one_time_expenses(db, user_id) if e.cash_flow_month_id == cash_flow_month_id
    ]

    channel_balances_out: dict[int, float] = {}
    for channel in channels:
        net = carry_in.get(channel.id, 0.0)
        net += income_by_channel.get(channel.id, 0.0)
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


def _income_by_channel(payouts: list[models.Payout], year: int, month: int) -> dict[int, float]:
    """Every Payout (across every PayoutTemplate) dated into (year, month),
    summed by receiving_channel_id -- a month can have several Payouts (one
    per template) once more than one template's payday lands in it, and
    #240 phase 5a's whole point is that those combine into one shared
    balance rather than staying separate per template."""
    income_by_channel: dict[int, float] = {}
    for payout in payouts:
        if (
            payout.date.year != year
            or payout.date.month != month
            or payout.receiving_channel_id is None
        ):
            continue
        income_by_channel[payout.receiving_channel_id] = income_by_channel.get(
            payout.receiving_channel_id, 0.0
        ) + float(payout.income_amount)
    return income_by_channel


def _income_by_channel_for_month(
    db: Session, cash_flow_month: models.CashFlowMonth, user_id: int | None
) -> dict[int, float]:
    """Single-month convenience wrapper around `_income_by_channel` for a
    caller (preview_canvas) that only ever needs one month's figure -- don't
    call this in a per-month loop, pull every Payout once instead (see
    `_all_channel_balances`)."""
    payouts = list(db.scalars(select(models.Payout).where(models.Payout.user_id == user_id)))
    return _income_by_channel(payouts, cash_flow_month.year, cash_flow_month.month)


def _all_channel_balances(
    db: Session, user_id: int
) -> tuple[dict[int, dict[int, float]], dict[int, list[tuple[models.Channel, float]]]]:
    """Every CashFlowMonth's carry-in and channel balances, computed once
    per request in a single chronological ((year, month) ascending) pass --
    each month's ending balances become the next month's carry-in, fed
    forward directly, rather than each month independently re-deriving
    every prior month's full balance calculation (the same exponential-time
    trap this function was originally written to fix across payout
    templates, see #67 -- #240 phase 5a reuses the same O(n) shape, just
    chained across calendar months now instead of templates, since every
    template sharing a month combines into that one month's balance rather
    than each getting its own step in the chain). Callers that need one
    month's data should index into the returned dicts rather than calling
    this per month in a loop."""
    channels = list_channels(db, user_id)
    cash_flow_months = list(
        db.scalars(
            select(models.CashFlowMonth)
            .where(models.CashFlowMonth.user_id == user_id)
            .order_by(models.CashFlowMonth.year, models.CashFlowMonth.month)
        )
    )
    # Paused expenses (Expense.active=False) are excluded here -- see #86 --
    # so they don't count toward the month's balance without needing to
    # touch the row's identity (still shown, unfiltered, on the Expenses
    # page itself via list_expenses()).
    all_expenses = [e for e in list_expenses(db, user_id) if e.active]
    # One-time expenses have no active flag -- they're all "live" until
    # deleted (individually or via Clear all) -- but share the same
    # channel_id/amount shape, so they combine into `expenses` below and
    # get subtracted from that month's channel balance exactly like a
    # recurring Expense row.
    all_one_time_expenses = list_one_time_expenses(db, user_id)
    all_payouts = list(db.scalars(select(models.Payout).where(models.Payout.user_id == user_id)))
    all_transfers = list_all_transfers(db, user_id)
    all_goal_contributions = list(
        db.scalars(
            select(models.GoalContribution).where(models.GoalContribution.user_id == user_id)
        )
    )

    carry_in_by_month: dict[int, dict[int, float]] = {}
    balances_by_month: dict[int, list[tuple[models.Channel, float]]] = {}
    # Seeded from each channel's persistent "Actual" balance (see issue #162)
    # rather than an implicit 0 -- this is the single choke point every
    # caller (channel_balances, cashflow_page_data, preview_canvas)
    # inherits the baseline through.
    carry: dict[int, float] = {c.id: float(c.current_amount) for c in channels}

    for cash_flow_month in cash_flow_months:
        carry_in_by_month[cash_flow_month.id] = carry
        income_by_channel = _income_by_channel(
            all_payouts, cash_flow_month.year, cash_flow_month.month
        )
        one_time_expenses = [
            e for e in all_one_time_expenses if e.cash_flow_month_id == cash_flow_month.id
        ]
        transfers = [t for t in all_transfers if t.cash_flow_month_id == cash_flow_month.id]
        goal_contributions = [
            gc for gc in all_goal_contributions if gc.cash_flow_month_id == cash_flow_month.id
        ]

        balances: list[tuple[models.Channel, float]] = []
        for channel in channels:
            net = carry.get(channel.id, 0.0)
            net += income_by_channel.get(channel.id, 0.0)
            net += sum(float(t.amount) for t in transfers if t.to_channel_id == channel.id)
            net -= sum(float(t.amount) for t in transfers if t.from_channel_id == channel.id)
            # Recurring Expense applies to every month unconditionally
            # (#240 phase 4) -- #240 already collapsed what used to be
            # multiple payout-template steps sharing a month into exactly
            # one CashFlowMonth row per calendar month, so there's no
            # longer a "multiple steps, one month" case that would double
            # /triple-count the same bill. Deduct the full active set once
            # per month, right here, so it reduces every month it's active
            # in rather than only the first -- one-time expenses stay
            # scoped per-month the same way, just via a separate list.
            net -= sum(float(e.amount) for e in all_expenses if e.channel_id == channel.id)
            net -= sum(float(e.amount) for e in one_time_expenses if e.channel_id == channel.id)
            net -= sum(float(gc.amount) for gc in goal_contributions if gc.channel_id == channel.id)
            balances.append((channel, net))
        balances_by_month[cash_flow_month.id] = balances
        carry = {c.id: net for c, net in balances}

    return carry_in_by_month, balances_by_month


def _carry_in_for_cash_flow_month(
    db: Session, cash_flow_month_id: int, user_id: int
) -> dict[int, float]:
    """Each channel's ending balance from the CashFlowMonth before this one
    (chronologically), so a month's leftover cash chains forward month to
    month. Single-month convenience wrapper around `_all_channel_balances`
    -- don't call this in a per-month loop, call `_all_channel_balances`
    once instead."""
    carry_in_by_month, _ = _all_channel_balances(db, user_id)
    return carry_in_by_month.get(cash_flow_month_id, {})


def channel_balances(
    db: Session, cash_flow_month_id: int, user_id: int
) -> list[tuple[models.Channel, float]]:
    """Single-month convenience wrapper around `_all_channel_balances` --
    don't call this in a per-month loop (each call recomputes every month),
    call `_all_channel_balances` once instead and index into its result."""
    _, balances_by_month = _all_channel_balances(db, user_id)
    return balances_by_month.get(cash_flow_month_id, [])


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
    # payout_template_id kept for API-shape compatibility -- see
    # _current_cash_flow_month_id's docstring.
    cash_flow_month_id = _current_cash_flow_month_id(db, user_id)
    balances = channel_balances(db, cash_flow_month_id, user_id)
    goals = list_goals(db, user_id)
    payout_template_count = len(list_payout_templates(db, user_id))
    contributed = {
        c.goal_id: float(c.amount)
        for c in _goal_contributions_for_month(db, cash_flow_month_id, user_id)
    }
    return _cashflow_warnings_from_balances(balances, goals, payout_template_count, contributed)


def overview_warnings(db: Session, user_id: int) -> list[dict]:
    """Cash flow warnings for the one combined month Cash Flow currently
    shows (#240 phase 5a) -- at most one entry now, rather than one per
    payout template, since every template shares that month. The entry's
    `payout_template` is a representative template (the soonest by
    payout_day, same pick as `next_payout_template`) used only for display
    wording ("goes negative on the Nth") -- a proper month-based label is
    deferred to #240 phase 5b, same as cashflow_page_data's own interim
    "cycle" key."""
    payout_templates = list_payout_templates(db, user_id)
    if not payout_templates:
        return []
    cash_flow_month_id = _most_recent_cash_flow_month_id(db, user_id)
    if cash_flow_month_id is None:
        return []

    balances = channel_balances(db, cash_flow_month_id, user_id)
    goals = list_goals(db, user_id)
    contributed = {
        c.goal_id: float(c.amount)
        for c in _goal_contributions_for_month(db, cash_flow_month_id, user_id)
    }
    warnings = _cashflow_warnings_from_balances(balances, goals, len(payout_templates), contributed)
    if not warnings["unfunded_channels"] and not warnings["underfunded_goals"]:
        return []
    return [{"payout_template": payout_templates[0], "warnings": warnings}]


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
        goal.name = data.name
        goal.target = data.target
        goal.months = data.months
        goal.channel_id = data.channel_id
        goal.round_up_to_hundred = data.round_up_to_hundred
        # allocated is freely editable (#238), not just a one-time seed --
        # keep the invariant allocated == starting_allocated +
        # sum(GoalContribution amounts) intact by re-solving
        # starting_allocated for the new allocated value, same as
        # create_goal's seed. Skip entirely when unchanged so an untouched
        # field doesn't pick up floating-point drift on every save.
        if data.allocated != float(goal.allocated):
            contributions_total = float(goal.allocated) - float(goal.starting_allocated)
            goal.starting_allocated = data.allocated - contributions_total
            goal.allocated = data.allocated
        db.commit()
        db.refresh(goal)
    return goal


def _goal_placements_for_month(
    db: Session, cash_flow_month_id: int, user_id: int | None
) -> list[models.GoalPlacement]:
    stmt = select(models.GoalPlacement).where(
        models.GoalPlacement.cash_flow_month_id == cash_flow_month_id,
        models.GoalPlacement.user_id == user_id,
    )
    return list(db.scalars(stmt))


def list_goal_placements(
    db: Session, payout_template_id: int, user_id: int
) -> list[models.GoalPlacement]:
    # payout_template_id kept for API-shape compatibility -- see
    # _current_cash_flow_month_id's docstring.
    return _goal_placements_for_month(db, _current_cash_flow_month_id(db, user_id), user_id)


def place_goal(
    db: Session, cash_flow_month_id: int, goal_id: int, x: float, y: float, user_id: int
) -> models.GoalPlacement:
    """`cash_flow_month_id` is the real, checked ownership boundary now
    (#240 phase 5b) -- see place_channel's docstring."""
    _require_owned(db, models.CashFlowMonth, cash_flow_month_id, user_id, "Cash flow month")
    _require_owned(db, models.Goal, goal_id, user_id, "Goal")
    placement = db.scalar(
        select(models.GoalPlacement).where(
            models.GoalPlacement.cash_flow_month_id == cash_flow_month_id,
            models.GoalPlacement.goal_id == goal_id,
            models.GoalPlacement.user_id == user_id,
        )
    )
    if placement is None:
        placement = models.GoalPlacement(
            cash_flow_month_id=cash_flow_month_id, goal_id=goal_id, x=x, y=y, user_id=user_id
        )
        db.add(placement)
    else:
        placement.x = x
        placement.y = y
    db.commit()
    db.refresh(placement)
    return placement


def remove_goal_placement(db: Session, cash_flow_month_id: int, goal_id: int, user_id: int) -> None:
    placement = db.scalar(
        select(models.GoalPlacement).where(
            models.GoalPlacement.cash_flow_month_id == cash_flow_month_id,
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
    today = date.today()
    upcoming_expenses: list[UpcomingExpenseEntry] = []
    if payout_template is not None:
        upcoming_expenses = [
            UpcomingExpenseEntry(e.name, e.channel, e.due_day, float(e.amount))
            for e in list_expenses(db, user_id)
            if e.active and not expense_is_paid(e, today)
        ]
        # OneTimeExpense has no due_day/paid/active concept (see its own
        # docstring) -- every one anchored to the one combined month Cash
        # Flow currently shows (#240 phase 5a) counts as "coming up" until
        # it's deleted, and its calendar date's day-of-month fills the same
        # "Due" column a recurring expense's due_day would.
        cash_flow_month_id = _most_recent_cash_flow_month_id(db, user_id)
        upcoming_expenses += [
            UpcomingExpenseEntry(e.name, e.channel, e.date.day, float(e.amount))
            for e in list_one_time_expenses(db, user_id)
            if e.cash_flow_month_id == cash_flow_month_id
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


def _clamp_day_to_month(day: int, year: int, month: int) -> date:
    """`day` as a real date within (year, month), clamped to that month's
    last day if it's shorter (e.g. day=31 in April -> April 30). The shared
    month-arithmetic core behind `_most_recent_monthly_occurrence` (clamps
    against *today*) and `ensure_payouts_for_month` (clamps into whatever
    target month navigation/lazy-generation asks for)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _most_recent_monthly_occurrence(day: int, today: date) -> date:
    """The most recent calendar date <= today whose day-of-month is `day`,
    clamped to the last day of a shorter month (e.g. day=31 in April -> 30).
    Still used by create_payout_template, which always dates a brand-new
    template's first Payout relative to *today* -- `ensure_payouts_for_month`
    below handles clamping into an arbitrary target month instead."""
    candidate = _clamp_day_to_month(day, today.year, today.month)
    if candidate <= today:
        return candidate
    month, year = today.month - 1, today.year
    if month == 0:
        month, year = 12, year - 1
    return _clamp_day_to_month(day, year, month)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """(year, month) shifted by `delta` whole months (either direction) --
    the plain calendar arithmetic behind Cash Flow's prev/next navigation."""
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def ensure_payouts_for_month(db: Session, user_id: int | None, year: int, month: int) -> None:
    """One `Payout` per `PayoutTemplate` dated into (year, month), if that
    template doesn't already have one there -- a `Payout` has no layout of
    its own to copy forward, it's just an income fact, so (unlike
    `ensure_cash_flow_month` below) there's nothing more to this than
    filling in whatever's missing. Flushes (not commits) so the caller's own
    transaction isn't ended early."""
    month_start = date(year, month, 1)
    month_end = _clamp_day_to_month(31, year, month)
    for template in list_payout_templates(db, user_id):
        exists = db.scalar(
            select(models.Payout.id).where(
                models.Payout.payout_template_id == template.id,
                models.Payout.date >= month_start,
                models.Payout.date <= month_end,
            )
        )
        if exists is not None:
            continue
        db.add(
            models.Payout(
                user_id=user_id,
                payout_template_id=template.id,
                date=_clamp_day_to_month(template.payout_day, year, month),
                income_amount=template.income_amount,
                receiving_channel_id=template.receiving_channel_id,
            )
        )
    db.flush()


def ensure_cash_flow_month(
    db: Session, user_id: int | None, year: int, month: int
) -> models.CashFlowMonth:
    """Get-or-create the CashFlowMonth for (year, month) -- the lazy-
    generation entry point behind Cash Flow's month navigation (#240 phase
    5b). Always backfills this month's Payouts first (via
    `ensure_payouts_for_month`) so its income figure is complete regardless
    of whether the CashFlowMonth row itself already existed.

    If the row is newly created, copies forward ChannelPlacement/
    GoalPlacement *positions only* from the most recent chronologically
    prior CashFlowMonth that actually has any placements -- never Transfer/
    GoalContribution amounts, which stay explicit/user-entered per month,
    same principle as every other amount in this app. A month with no
    placed-on-canvas prior month at all (e.g. the very first month this
    user ever has) is simply left empty, same as today."""
    ensure_payouts_for_month(db, user_id, year, month)
    cash_flow_month = db.scalar(
        select(models.CashFlowMonth).where(
            models.CashFlowMonth.user_id == user_id,
            models.CashFlowMonth.year == year,
            models.CashFlowMonth.month == month,
        )
    )
    if cash_flow_month is not None:
        db.commit()
        return cash_flow_month

    cash_flow_month = models.CashFlowMonth(user_id=user_id, year=year, month=month)
    db.add(cash_flow_month)
    db.flush()  # id available below without ending the transaction early

    prior_months = db.scalars(
        select(models.CashFlowMonth)
        .where(
            models.CashFlowMonth.user_id == user_id,
            models.CashFlowMonth.id != cash_flow_month.id,
            or_(
                models.CashFlowMonth.year < year,
                and_(models.CashFlowMonth.year == year, models.CashFlowMonth.month < month),
            ),
        )
        .order_by(models.CashFlowMonth.year.desc(), models.CashFlowMonth.month.desc())
    )
    for prior in prior_months:
        channel_placements = _channel_placements_for_month(db, prior.id, user_id)
        goal_placements = _goal_placements_for_month(db, prior.id, user_id)
        if not channel_placements and not goal_placements:
            continue
        for placement in channel_placements:
            db.add(
                models.ChannelPlacement(
                    user_id=user_id,
                    cash_flow_month_id=cash_flow_month.id,
                    channel_id=placement.channel_id,
                    x=placement.x,
                    y=placement.y,
                )
            )
        for placement in goal_placements:
            db.add(
                models.GoalPlacement(
                    user_id=user_id,
                    cash_flow_month_id=cash_flow_month.id,
                    goal_id=placement.goal_id,
                    x=placement.x,
                    y=placement.y,
                )
            )
        break

    db.commit()
    return cash_flow_month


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
    today = date.today()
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
        "expenses": list_expenses(db, user_id, q),
        "one_time_expenses": list_one_time_expenses(db, user_id, one_time_expense_q),
        "today": today,
        "today_iso": today.isoformat(),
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


def cashflow_page_data(
    db: Session, user_id: int, year: int | None = None, month: int | None = None
) -> dict:
    """#240 phase 5b adds real month navigation on top of phase 5a's single
    combined section: `year`/`month` pick which CashFlowMonth to show,
    defaulting to the real current month (`date.today()`, same "today" gap
    as `User.timezone`'s docstring -- not a regression to fix here) when
    neither is given. `ensure_cash_flow_month` lazily generates whatever
    month is requested (backfilling its Payouts, copying forward channel/
    goal placement positions from the most recent prior month on first
    visit) rather than only ever showing whatever already happens to exist,
    so `payout_data` always has exactly one entry now -- there's no more
    "brand new user, nothing to show yet" empty-list case, since visiting
    any month (including today's, on a first-ever visit) ensures it."""
    currency_symbol = currency_symbol_for(get_user(db, user_id))
    payout_templates = list_payout_templates(db, user_id)
    channels = list_channels(db, user_id)
    goals = list_goals(db, user_id)
    # Same exclusion as _all_channel_balances -- keeps the canvas's per-
    # channel expense breakdown consistent with the balances it's shown
    # alongside (a paused expense doesn't visually deduct here either).
    all_expenses = [e for e in list_expenses(db, user_id) if e.active]
    all_one_time_expenses = list_one_time_expenses(db, user_id)
    payout_template_count = len(payout_templates)
    goal_entries: list[dict[str, Any]] = [
        {"goal": g, "per_payout": goal_payout_amount(g, payout_template_count)} for g in goals
    ]
    # #209: a Goal with a channel_id gets the same auto-attached, no-manual-
    # placement treatment as an Expense -- it never goes through
    # GoalPlacement/the toolbox at all (see goals_by_channel below). A Goal
    # without a channel_id keeps today's fully manual toolbox/placement flow
    # unchanged, so only these split out of goal_entries for that flow.
    toolbox_goal_entries = [e for e in goal_entries if e["goal"].channel_id is None]

    today = date.today()
    target_year = year if year is not None else today.year
    target_month = month if month is not None else today.month
    cash_flow_month = ensure_cash_flow_month(db, user_id, target_year, target_month)
    cash_flow_month_id = cash_flow_month.id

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

    # Computed once for the whole request (O(n) in the number of
    # CashFlowMonths the user has history for) -- see `_all_channel_balances`.
    carry_in_by_month, balances_by_month = _all_channel_balances(db, user_id)

    expenses: list[models.Expense | models.OneTimeExpense] = list(all_expenses)
    expenses += [e for e in all_one_time_expenses if e.cash_flow_month_id == cash_flow_month_id]
    transfers = _order_transfers(channels, _transfers_for_month(db, cash_flow_month_id, user_id))
    goal_contributions = _goal_contributions_for_month(db, cash_flow_month_id, user_id)
    balances = balances_by_month.get(cash_flow_month_id, [])
    # Matches `cashflow_warnings`'s own (non-summing, last-write-wins) dict
    # construction so the embedded "warnings" below stay identical to a
    # direct `cashflow_warnings(db, cash_flow_month_id, user_id)` call.
    contributed_for_warnings = {c.goal_id: float(c.amount) for c in goal_contributions}
    contributed_by_goal: dict[int, float] = {}
    for gc in goal_contributions:
        contributed_by_goal[gc.goal_id] = contributed_by_goal.get(gc.goal_id, 0.0) + float(
            gc.amount
        )

    channel_placements = _channel_placements_for_month(db, cash_flow_month_id, user_id)
    goal_placements = _goal_placements_for_month(db, cash_flow_month_id, user_id)
    position_by_channel = {p.channel_id: (p.x, p.y) for p in channel_placements}
    position_by_goal = {p.goal_id: (p.x, p.y) for p in goal_placements}
    placed_channel_ids = set(position_by_channel)
    placed_goal_ids = set(position_by_goal)

    # #209: one read-only, auto-attached goal node per channel-linked Goal,
    # grouped by channel the same way expenses_by_channel groups Expenses --
    # these never go through GoalPlacement/placed_goals/available_goals, so
    # they're built from goal_entries directly rather than toolbox_goal_entries.
    goals_by_channel: dict[int, list[dict[str, Any]]] = {}
    for entry in goal_entries:
        goal = entry["goal"]
        if goal.channel_id is None:
            continue
        goals_by_channel.setdefault(goal.channel_id, []).append(
            {
                "goal": goal,
                "per_payout": entry["per_payout"],
                "contributed": contributed_by_goal.get(goal.id, 0.0),
            }
        )
    # A goal-contribution edge stays fully interactive regardless of whether
    # its goal is manually placed or auto-attached -- both kinds of goal
    # "have a position on canvas" (gating whether to draw the edge) once
    # their channel is actually on the canvas, same as an Expense node.
    goal_node_ids = placed_goal_ids | {
        g.id for g in goals if g.channel_id is not None and g.channel_id in placed_channel_ids
    }

    # One read-only "Expenses" node per channel, aggregating that channel's
    # expenses for this month. Positioned client-side, directly below
    # whatever the channel's actual rendered height turns out to be (see
    # redrawCanvas) rather than a fixed server-guessed offset -- channel
    # node height varies with content (carry-in note, etc.), so a fixed
    # offset can't guarantee no overlap. items_json also lets a freshly
    # toolbox-placed channel (not yet saved, so not in expenses_by_channel's
    # server-rendered form) get its own expense node synthesized
    # client-side in placeNode().
    expenses_by_channel: dict[int, dict[str, Any]] = {}
    for expense in expenses:
        entry = expenses_by_channel.setdefault(expense.channel_id, {"total": 0.0, "items": []})
        entry["total"] += float(expense.amount)
        entry["items"].append(expense)
    for entry in expenses_by_channel.values():
        entry["items_json"] = json.dumps(
            [{"name": item.name, "amount": float(item.amount)} for item in entry["items"]]
        )

    payout_data = [
        {
            "cash_flow_month_id": cash_flow_month_id,
            "month_label": month_label(cash_flow_month.year, cash_flow_month.month),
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
            "carry_in": carry_in_by_month.get(cash_flow_month_id, {}),
            "warnings": _cashflow_warnings_from_balances(
                balances, goals, payout_template_count, contributed_for_warnings
            ),
            "expenses_by_channel": expenses_by_channel,
            "goals_by_channel": goals_by_channel,
            "position_by_channel": position_by_channel,
            "position_by_goal": position_by_goal,
            "goal_node_ids": goal_node_ids,
            "placed_channels": [c for c in channels if c.id in placed_channel_ids],
            "placed_goals": [e for e in toolbox_goal_entries if e["goal"].id in placed_goal_ids],
            "available_channels": [c for c in channels if c.id not in placed_channel_ids],
            "available_goals": [
                e for e in toolbox_goal_entries if e["goal"].id not in placed_goal_ids
            ],
        }
    ]
    return {
        "channels": channels,
        "goals": goal_entries,
        "payout_data": payout_data,
        "nav": nav,
        # Page-level, not per-month -- the nudge is about the section/
        # feature itself (Transfers), so "empty" means no transfers anywhere
        # yet, not "this one month has none".
        "show_nudge": needs_nudge(
            db, user_id, "cashflow", is_empty=not _has_any_transfers(db, user_id)
        ),
    }


# --- Calendar -----------------------------------------------------------------


def _calendar_day_entry(
    day: date,
    bills_by_day: dict[int, list[models.Expense]],
    payouts_by_date: dict[date, list[models.Payout]],
    today: date,
) -> dict[str, Any]:
    """One calendar-grid day cell's (or the day-detail panel's) bills/
    payouts -- shared so the grid and the day-detail panel can't drift out
    of sync. A bill is excluded only when `day` falls in the real current
    month *and* it's already marked paid for that month
    (`expense_is_paid`) -- the same due_day in a different month (viewed
    month, past or future) still shows, since a paid marker only ever
    applies to the real current month (#236). `overdue` (used for the
    mockup's dashed-outline chip treatment) is set only for an unpaid bill
    whose day has already passed in the real current month -- a due_day in
    a past *viewed* month isn't flagged, since nothing about an old month's
    unpaid-looking bill is actionable."""
    is_real_current_month = (day.year, day.month) == (today.year, today.month)
    bills = []
    for expense in bills_by_day.get(day.day, []):
        if is_real_current_month and expense_is_paid(expense, today):
            continue
        bills.append({"expense": expense, "overdue": is_real_current_month and day < today})
    return {
        "date": day,
        "is_today": day == today,
        "bills": bills,
        "payouts": list(payouts_by_date.get(day, [])),
    }


def calendar_page_data(
    db: Session,
    user_id: int,
    year: int | None = None,
    month: int | None = None,
    selected_date: date | None = None,
) -> dict:
    """New top-level Calendar section (#241): a month grid surfacing, per
    day, which recurring Expense bills are due and which Payouts are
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
    today = date.today()
    target_year = year if year is not None else today.year
    target_month = month if month is not None else today.month

    prev_year, prev_month = _shift_month(target_year, target_month, -1)
    next_year, next_month = _shift_month(target_year, target_month, 1)
    for ensure_year, ensure_month in (
        (prev_year, prev_month),
        (target_year, target_month),
        (next_year, next_month),
    ):
        ensure_payouts_for_month(db, user_id, ensure_year, ensure_month)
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
    payouts_by_date: dict[date, list[models.Payout]] = {}
    for payout in payouts:
        payouts_by_date.setdefault(payout.date, []).append(payout)

    weeks: list[list[dict[str, Any]]] = []
    cursor = grid_start
    while cursor <= grid_end:
        week = []
        for _ in range(7):
            entry = _calendar_day_entry(cursor, bills_by_day, payouts_by_date, today)
            entry["is_month"] = cursor.year == target_year and cursor.month == target_month
            week.append(entry)
            cursor += timedelta(days=1)
        weeks.append(week)

    if selected_date is None:
        selected_date = today if nav["is_current_month"] else first_of_month
    # Covers a selected day outside the grid_start..grid_end range this call
    # already ensured Payouts for (e.g. a stale query param naming a day far
    # from the viewed month) -- idempotent/cheap even when it's already
    # covered, so no need to special-case the common case separately.
    ensure_payouts_for_month(db, user_id, selected_date.year, selected_date.month)
    db.commit()
    selected_payouts = list(
        db.scalars(
            select(models.Payout).where(
                models.Payout.user_id == user_id, models.Payout.date == selected_date
            )
        )
    )
    selected = _calendar_day_entry(
        selected_date, bills_by_day, {selected_date: selected_payouts}, today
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
    # Paired 1:1 with PayoutTemplate since #240 phase 2 (see
    # create_payout_template) -- kept orphan-assignable alongside it so
    # assign-orphans can't leave a user's reclaimed payout templates
    # pointing at a still-orphaned Payout row.
    models.Payout,
    # The one combined canvas per month (#240 phase 5a) -- kept
    # orphan-assignable alongside Payout above for the same reason.
    models.CashFlowMonth,
    models.Expense,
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


def delete_user_and_data(db: Session, user_id: int) -> None:
    """Delete a user and every row they own, in FK-dependency order (children
    before parents -- there's no ON DELETE CASCADE at the DB level, FKs
    default to RESTRICT, so deleting parents first would fail). There was
    previously no way to do this at all, CLI or otherwise -- see issue #65."""
    for model in (
        # 4 of these reference CashFlowMonth (not Payout/PayoutTemplate
        # directly) as of #240 phase 5a -- see CashFlowMonth's docstring --
        # so they must come before CashFlowMonth itself below. Expense
        # references neither (it dropped its PayoutTemplate tie in #240
        # phase 4), so it isn't among those 4, but OneTimeExpense still
        # needs to come before CashFlowMonth the same way.
        models.GoalContribution,
        models.ChannelPlacement,
        models.GoalPlacement,
        models.Transfer,
        models.Expense,
        models.OneTimeExpense,
        # Must come after the 5 CashFlowMonth-referencing models above and
        # before PayoutTemplate below -- both RESTRICT, no cascade.
        models.CashFlowMonth,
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
    for model in (
        models.GoalContribution,
        models.ChannelPlacement,
        models.GoalPlacement,
        models.Transfer,
        models.Expense,
        models.OneTimeExpense,
        models.CashFlowMonth,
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
