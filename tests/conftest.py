import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from collections.abc import Callable, Generator
from datetime import UTC, date, datetime, time
from typing import Any

import httpx
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import clock, crud, models, schemas
from app import oauth as oauth_module
from app.auth import get_current_user
from app.csrf import csrf_protect
from app.database import Base, get_db
from app.main import app
from app.rate_limit import limiter

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

TEST_USER_ID = 1

# What "today" is in every test that doesn't pin its own.
DEFAULT_TODAY = date(2026, 9, 20)


def _override_get_db() -> Generator[Session, None, None]:
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


def _override_get_current_user(db: Session = Depends(get_db)) -> models.User:
    # Depends on get_db (transitively the overridden _override_get_db) rather
    # than opening its own session, matching production's real
    # get_current_user -- FastAPI caches a dependency's result per request,
    # so this shares the same session as any route's own `db` parameter.
    # A separate session here would return a *detached* User: mutating it
    # and committing through the route's own `db` session silently does
    # nothing, since that session's identity map never held this object.
    user = db.get(models.User, TEST_USER_ID)
    assert user is not None
    return user


async def _override_csrf_protect() -> None:
    return None


app.dependency_overrides[get_db] = _override_get_db
app.dependency_overrides[get_current_user] = _override_get_current_user
app.dependency_overrides[csrf_protect] = _override_csrf_protect


def payout_id(user_id: int = TEST_USER_ID) -> str:
    """The user's first payout template id, creating a zero-income one on the
    28th if they have none -- expenses can't be added without a payout."""
    db = TestingSessionLocal()
    try:
        templates = crud.list_payout_templates(db, user_id)
        if not templates:
            data = schemas.PayoutTemplateCreate(payout_day=28)
            return str(crud.create_payout_template(db, data, user_id).id)
        return str(templates[0].id)
    finally:
        db.close()


def board_id(payout_template_id: int | str) -> str:
    """The template's first board."""
    db = TestingSessionLocal()
    try:
        stmt = select(models.Payout.id).where(
            models.Payout.payout_template_id == int(payout_template_id)
        )
        return str(db.scalars(stmt.order_by(models.Payout.date)).first())
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _reset_db() -> Generator[None, None, None]:
    # slowapi's in-memory storage lives for the whole test process, not per
    # request/session like the DB above -- without resetting it here, every
    # test's calls against a rate-limited route (e.g. /auth/*/start,
    # /signup) share one running counter with every other test
    # that happens to touch the same route, so later tests start failing
    # with 429s that have nothing to do with what they're actually testing.
    limiter.reset()
    Base.metadata.create_all(engine)
    db = TestingSessionLocal()
    # Onboarding already "complete" -- this fixture's user backs nearly every
    # test in the suite, most of which have nothing to do with onboarding and
    # would otherwise get redirected out of Overview by needs_onboarding().
    # Tests that actually exercise onboarding (tests/test_auth.py) create
    # their own fresh user via crud.create_user() instead of this fixture.
    db.add(
        models.User(
            id=TEST_USER_ID,
            email="test@example.com",
            onboarding_completed_at=datetime.now(UTC),
        )
    )
    db.commit()
    db.close()
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real get_current_user leaves the user on request.state, which is what
    base.html reads; the override above doesn't."""
    override = app.dependency_overrides[get_current_user]

    def with_state(request: Request, db: Session = Depends(get_db)) -> models.User:
        user: models.User = override(db)
        request.state.user = user
        return user

    monkeypatch.setitem(app.dependency_overrides, get_current_user, with_state)


class _FakeOAuthResponse:
    """Stands in for an httpx.Response -- only .json() is ever used."""

    def __init__(self, data: Any) -> None:
        self._data = data

    def json(self) -> Any:
        return self._data


class _FakeOAuthClient:
    """Stands in for authlib's StarletteOAuth2App -- no real network calls."""

    def __init__(
        self, token: dict[str, Any], get_responses: dict[str, _FakeOAuthResponse] | None = None
    ) -> None:
        self._token = token
        self._get_responses = get_responses or {}

    async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse:
        return RedirectResponse(url=redirect_uri, status_code=302)

    async def authorize_access_token(self, request: Request) -> dict[str, Any]:
        return self._token

    async def get(self, url: str, token: Any = None) -> _FakeOAuthResponse:
        return self._get_responses[url]


def _fake_oauth_client_for(
    provider: str, email: str | None, provider_user_id: str, email_verified: bool
) -> _FakeOAuthClient:
    if provider == "google":
        userinfo = {"sub": provider_user_id, "email": email, "email_verified": email_verified}
        return _FakeOAuthClient({"userinfo": userinfo})
    emails = [{"email": email, "primary": True, "verified": email_verified}] if email else []
    return _FakeOAuthClient(
        {},
        get_responses={
            "user": _FakeOAuthResponse({"id": provider_user_id}),
            "user/emails": _FakeOAuthResponse(emails),
        },
    )


def oauth_login(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    email: str | None,
    provider_user_id: str,
    provider: str = "google",
    invite_key: str = "",
    keep_signed_in: bool = False,
    email_verified: bool = True,
    intent: str = "login",
    terms_accepted: bool = True,
) -> httpx.Response:
    """Drives a client through /auth/<provider>/start + /callback with a faked
    provider exchange -- see app/routers/oauth.py. Reused by every test that
    needs a real (session-cookie based) login without hitting a real provider.
    `intent` mirrors the hidden form field login.html/signup.html send.
    `terms_accepted` mirrors signup.html's required checkbox -- defaults to
    True so every existing signup-intent call site keeps succeeding; only
    matters for a genuinely-new-user signup (see crud.resolve_oauth_login)."""
    fake_client = _fake_oauth_client_for(provider, email, provider_user_id, email_verified)
    monkeypatch.setattr(oauth_module.oauth, "create_client", lambda name: fake_client)

    client.get(
        f"/auth/{provider}/start",
        params={
            "invite_key": invite_key,
            "keep_signed_in": keep_signed_in,
            "intent": intent,
            "terms_accepted": terms_accepted,
        },
        follow_redirects=False,
    )
    return client.get(f"/auth/{provider}/callback", follow_redirects=False)


def today() -> date:
    """Today for a user with no timezone, as the app sees it."""
    return clock.today_in(None)


@pytest.fixture
def freeze_instant(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Pins the moment the app reads "today" from."""

    def freeze(instant: datetime) -> None:
        monkeypatch.setattr(clock, "utcnow", lambda: instant)

    return freeze


@pytest.fixture(autouse=True)
def _pinned_today(freeze_instant: Callable[[datetime], None]) -> None:
    freeze_instant(datetime.combine(DEFAULT_TODAY, time(12), UTC))


@pytest.fixture
def freeze_today(freeze_instant: Callable[[datetime], None]) -> Callable[[date], None]:
    """Pins today. One-time expenses are listed by month, so tests with fixed
    dates have to say what month it is."""

    def freeze(on: date) -> None:
        freeze_instant(datetime.combine(on, time(12), UTC))

    return freeze


@pytest.fixture
def start_of_september(freeze_today: Callable[[date], None]) -> None:
    """A new payout starts at its next pay day, so on the 1st every payday's
    first board is this month's."""
    freeze_today(date(2026, 9, 1))


@pytest.fixture
def september_2026(freeze_today: Callable[[date], None]) -> None:
    freeze_today(date(2026, 9, 20))
