import re
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_plus

import httpx
import pytest
from authlib.integrations.base_client import OAuthError
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app import auth, crud, models, schemas
from app import oauth as oauth_module
from app.auth import get_current_user
from app.main import app
from tests.conftest import TestingSessionLocal
from tests.conftest import oauth_login as _oauth_login

# Without the app shell, whose loading skeletons repeat page text.
FRAGMENT = {"HX-Request": "true"}


@pytest.fixture
def real_client() -> Generator[TestClient, None, None]:
    """A client that goes through the real get_current_user dependency (session
    cookie based), instead of the global test override every other test uses."""
    original = app.dependency_overrides.pop(get_current_user, None)
    yield TestClient(app)
    if original is not None:
        app.dependency_overrides[get_current_user] = original


def _create_user(email: str) -> int:
    db = TestingSessionLocal()
    try:
        user = crud.create_user(db, email)
        return user.id
    finally:
        db.close()


def _create_signup_key(max_uses: int = 1, expires_at: datetime | None = None) -> str:
    db = TestingSessionLocal()
    try:
        key = crud.create_signup_key(db, max_uses=max_uses, expires_at=expires_at)
        return key.key
    finally:
        db.close()


def test_signup_key_is_15_random_alphanumeric_characters() -> None:
    key = _create_signup_key()
    assert len(key) == 15
    assert key.isalnum()


def _oauth_login_erroring(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, provider: str = "google"
) -> httpx.Response:
    class _ErroringClient:
        async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse:
            return RedirectResponse(url=redirect_uri, status_code=302)

        async def authorize_access_token(self, request: Request) -> dict[str, object]:
            raise OAuthError("access_denied")

    monkeypatch.setattr(oauth_module.oauth, "create_client", lambda name: _ErroringClient())
    client.get(f"/auth/{provider}/start", follow_redirects=False)
    return client.get(f"/auth/{provider}/callback", follow_redirects=False)


def test_oauth_login_existing_user_logs_in(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")

    response = _oauth_login(
        real_client, monkeypatch, email="alice@example.com", provider_user_id="google-alice"
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert real_client.get("/").status_code == 200

    db = TestingSessionLocal()
    try:
        identity = crud.get_oauth_identity(db, "google", "google-alice")
        assert identity is not None
        assert identity.email == "alice@example.com"
    finally:
        db.close()


def test_oauth_callback_error_redirects_with_message(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _oauth_login_erroring(real_client, monkeypatch)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")
    assert "cancelled" in response.headers["location"]


def test_oauth_login_without_verified_email_shows_error(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="google-alice",
        email_verified=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")
    assert "verified email" in unquote_plus(response.headers["location"])


def test_oauth_invalid_provider_404(real_client: TestClient) -> None:
    assert real_client.get("/auth/facebook/start").status_code == 404
    assert real_client.get("/auth/facebook/callback").status_code == 404


def test_logout_clears_session(real_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    real_client.post("/logout")

    response = real_client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_signup_form_redirects_when_already_logged_in(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.get("/signup", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_signup_form_starts_with_provider_buttons_disabled(client: TestClient) -> None:
    response = client.get("/signup")
    assert response.status_code == 200
    assert "disabled" in response.text


def test_signup_form_shows_a_hint_when_no_invite_key_given(client: TestClient) -> None:
    response = client.get("/signup")
    assert response.status_code == 200
    assert "Open your invite link to continue" in response.text
    assert "text-rust" not in response.text
    assert "disabled" in response.text


def test_signup_form_has_required_terms_checkbox_linking_to_terms_page(
    client: TestClient,
) -> None:
    """Regression test for #171: signup.html's ToS checkbox must be
    `required` (native HTML5 validation blocks submission without JS) and
    link to a real /terms page."""
    response = client.get("/signup")
    assert response.status_code == 200
    assert 'name="terms_accepted"' in response.text
    assert 'name="terms_accepted" required' in response.text
    assert 'href="/terms"' in response.text


def test_terms_page_renders_without_auth(client: TestClient) -> None:
    response = client.get("/terms")
    assert response.status_code == 200
    assert "Terms of Service" in response.text


def test_signup_form_prefills_and_validates_invite_key_from_query_param(
    client: TestClient,
) -> None:
    key = _create_signup_key()

    response = client.get("/signup", params={"invite_key": key})
    assert response.status_code == 200
    assert f'value="{key}"' in response.text
    assert "disabled" not in response.text


def test_signup_form_shows_error_for_bad_invite_key_query_param(client: TestClient) -> None:
    response = client.get("/signup", params={"invite_key": "LEDGER-NOPE-NOPE"})
    assert response.status_code == 200
    assert "invalid or has expired" in response.text
    assert "disabled" in response.text


def test_oauth_signup_success_creates_account_logs_in_and_redeems_key(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _create_signup_key()

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="newuser@example.com",
        provider_user_id="g-new",
        invite_key=key,
        intent="signup",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert real_client.get("/").status_code == 200

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "newuser@example.com")
        assert user is not None
        assert user.terms_accepted_at is not None
        key_row = db.scalar(select(models.SignupKey).where(models.SignupKey.key == key))
        assert key_row is not None
        assert key_row.use_count == 1
    finally:
        db.close()


def test_oauth_signup_rejects_without_terms_accepted(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test for #171: a genuinely-new-user signup must reject
    (not silently create the account) when the ToS checkbox wasn't
    accepted -- a backstop against a tampered/direct request bypassing
    signup.html's required checkbox, mirroring invite-key strictness."""
    key = _create_signup_key()

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="noterms@example.com",
        provider_user_id="g-noterms",
        invite_key=key,
        intent="signup",
        terms_accepted=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/signup?")
    assert "Terms of Service" in unquote_plus(response.headers["location"])

    db = TestingSessionLocal()
    try:
        assert crud.get_user_by_email(db, "noterms@example.com") is None
        key_row = db.scalar(select(models.SignupKey).where(models.SignupKey.key == key))
        assert key_row is not None
        assert key_row.use_count == 0
    finally:
        db.close()


def test_oauth_login_unaffected_by_terms_accepted_flag(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test for #171: the terms-acceptance gate only applies to
    resolve_oauth_login's genuinely-new-user branch -- an existing user
    logging back in (intent="login", no checkbox on that page at all) must
    never be blocked by this flag, regardless of its value."""
    _create_user("alice@example.com")

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-alice",
        intent="login",
        terms_accepted=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_oauth_signup_via_github_creates_account(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _create_signup_key()

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="ghuser@example.com",
        provider_user_id="12345",
        provider="github",
        invite_key=key,
        intent="signup",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    db = TestingSessionLocal()
    try:
        assert crud.get_user_by_email(db, "ghuser@example.com") is not None
        assert crud.get_oauth_identity(db, "github", "12345") is not None
    finally:
        db.close()


def test_oauth_signup_rejects_missing_key_for_unknown_email(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _oauth_login(
        real_client, monkeypatch, email="newuser@example.com", provider_user_id="g-new"
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/signup?")
    assert "invite key" in unquote_plus(response.headers["location"])

    db = TestingSessionLocal()
    try:
        assert crud.get_user_by_email(db, "newuser@example.com") is None
    finally:
        db.close()


def test_oauth_signup_rejects_invalid_key(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _oauth_login(
        real_client,
        monkeypatch,
        email="newuser@example.com",
        provider_user_id="g-new",
        invite_key="LEDGER-NOPE-NOPE",
        intent="signup",
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/signup?")
    assert "invalid or has expired" in unquote_plus(response.headers["location"])


def test_oauth_signup_rejects_expired_key(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _create_signup_key(expires_at=datetime.now(UTC) - timedelta(days=1))

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="newuser@example.com",
        provider_user_id="g-new",
        invite_key=key,
        intent="signup",
    )
    assert response.status_code == 303
    assert "invalid or has expired" in unquote_plus(response.headers["location"])


def test_oauth_signup_rejects_exhausted_key(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _create_signup_key(max_uses=1)
    _oauth_login(
        real_client,
        monkeypatch,
        email="first@example.com",
        provider_user_id="g-1",
        invite_key=key,
        intent="signup",
    )
    real_client.post("/logout")

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="second@example.com",
        provider_user_id="g-2",
        invite_key=key,
        intent="signup",
    )
    assert response.status_code == 303
    assert "invalid or has expired" in unquote_plus(response.headers["location"])


def test_oauth_login_auto_links_existing_email_without_key(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An email that already has a User row (e.g. from manage_users.py create,
    or a prior signup) can sign in via OAuth with no invite key -- this is how
    pre-existing accounts get migrated onto OAuth."""
    user_id = _create_user("alice@example.com")

    response = _oauth_login(
        real_client, monkeypatch, email="alice@example.com", provider_user_id="g-alice"
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    db = TestingSessionLocal()
    try:
        identity = crud.get_oauth_identity(db, "google", "g-alice")
        assert identity is not None
        assert identity.user_id == user_id
    finally:
        db.close()


def test_oauth_login_auto_links_email_with_different_casing(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test for #71: an operator-created account
    ("Alice@Example.com", however they happened to type it) must still
    auto-link when the OAuth provider returns a differently-cased but
    equivalent verified email -- otherwise this silently creates a second
    account for the same mailbox instead of linking to the existing one."""
    user_id = _create_user("Alice@Example.com")

    response = _oauth_login(
        real_client, monkeypatch, email="alice@example.com", provider_user_id="g-alice"
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    db = TestingSessionLocal()
    try:
        identity = crud.get_oauth_identity(db, "google", "g-alice")
        assert identity is not None
        assert identity.user_id == user_id
        # No duplicate account for the same mailbox under a different casing.
        assert db.query(models.User).filter(models.User.email == "alice@example.com").count() == 1
    finally:
        db.close()


def test_create_user_stores_email_lowercase() -> None:
    db = TestingSessionLocal()
    try:
        user = crud.create_user(db, "Bob@Example.COM")
        assert user.email == "bob@example.com"
    finally:
        db.close()


def test_get_user_by_email_is_case_insensitive() -> None:
    db = TestingSessionLocal()
    try:
        user = crud.create_user(db, "carol@example.com")
        found = crud.get_user_by_email(db, "CAROL@Example.com")
        assert found is not None
        assert found.id == user.id
    finally:
        db.close()


def test_oauth_login_links_second_provider_to_same_account(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _create_signup_key()
    _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-alice",
        provider="google",
        invite_key=key,
        intent="signup",
    )
    real_client.post("/logout")

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="gh-alice",
        provider="github",
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "alice@example.com")
        assert user is not None
        google_identity = crud.get_oauth_identity(db, "google", "g-alice")
        github_identity = crud.get_oauth_identity(db, "github", "gh-alice")
        assert google_identity is not None and github_identity is not None
        assert google_identity.user_id == github_identity.user_id == user.id
    finally:
        db.close()


def test_oauth_signup_blocks_already_linked_identity(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/signup for a Google identity that's already linked to an account
    doesn't silently log in -- it bounces to /login with an explanatory
    message, so "wrong button" clicks don't look like a fresh account."""
    key = _create_signup_key()
    _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-alice",
        invite_key=key,
        intent="signup",
    )
    real_client.post("/logout")

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-alice",
        intent="signup",
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")
    assert "already have an account" in unquote_plus(response.headers["location"])

    # Bounced, not logged in.
    home = real_client.get("/", follow_redirects=False)
    assert home.status_code == 303
    assert home.headers["location"] == "/login"


def test_oauth_signup_blocks_matching_email_different_provider(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same block, but for the auto-link case: signing up (not logging in)
    with a provider identity whose email already has an account."""
    _create_user("alice@example.com")

    response = _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="gh-alice",
        provider="github",
        intent="signup",
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")
    assert "already have an account" in unquote_plus(response.headers["location"])

    db = TestingSessionLocal()
    try:
        # No identity got linked -- the block happens before that step.
        assert crud.get_oauth_identity(db, "github", "gh-alice") is None
    finally:
        db.close()


def test_keep_signed_in_survives_the_default_idle_timeout(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")

    monkeypatch.setattr(auth.time, "time", lambda: 1000.0)
    _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-1",
        keep_signed_in=True,
    )

    past_default_idle = 1000.0 + auth.SESSION_IDLE_TIMEOUT_SECONDS + 1
    monkeypatch.setattr(auth.time, "time", lambda: past_default_idle)
    assert real_client.get("/").status_code == 200


def test_keep_signed_in_still_expires_after_its_own_absolute_cap(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")

    monkeypatch.setattr(auth.time, "time", lambda: 1000.0)
    _oauth_login(
        real_client,
        monkeypatch,
        email="alice@example.com",
        provider_user_id="g-1",
        keep_signed_in=True,
    )

    past_keep_signed_in_cap = 1000.0 + auth.KEEP_SIGNED_IN_ABSOLUTE_TIMEOUT_SECONDS + 1
    monkeypatch.setattr(auth.time, "time", lambda: past_keep_signed_in_cap)
    response = real_client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_unauthenticated_plain_request_redirects_to_login(real_client: TestClient) -> None:
    response = real_client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_unauthenticated_htmx_request_gets_hx_redirect(real_client: TestClient) -> None:
    response = real_client.get("/goals", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/login"


def test_idle_session_is_rejected(real_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    future = 1000.0 + auth.SESSION_IDLE_TIMEOUT_SECONDS + 1
    monkeypatch.setattr(auth.time, "time", lambda: future)

    response = real_client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_activity_slides_the_idle_window(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")

    monkeypatch.setattr(auth.time, "time", lambda: 1000.0)
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    just_under_idle_timeout = 1000.0 + auth.SESSION_IDLE_TIMEOUT_SECONDS - 1
    monkeypatch.setattr(auth.time, "time", lambda: just_under_idle_timeout)
    assert real_client.get("/").status_code == 200

    # Idle window slid forward on that last request, so another near-timeout
    # gap from *there* should still be authenticated.
    monkeypatch.setattr(
        auth.time, "time", lambda: just_under_idle_timeout + auth.SESSION_IDLE_TIMEOUT_SECONDS - 1
    )
    assert real_client.get("/").status_code == 200


def test_absolute_session_lifetime_is_enforced_despite_activity(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")

    monkeypatch.setattr(auth.time, "time", lambda: 1000.0)
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    # Stay active often enough to never hit the idle timeout, but long enough
    # to blow past the absolute session lifetime.
    step = auth.SESSION_IDLE_TIMEOUT_SECONDS - 1
    now = 1000.0
    deadline = 1000.0 + auth.SESSION_ABSOLUTE_TIMEOUT_SECONDS + step
    response = None
    while now < deadline:
        now += step
        monkeypatch.setattr(auth.time, "time", lambda now=now: now)
        response = real_client.get("/", follow_redirects=False)

    assert response is not None
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_cross_user_data_isolation(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _create_user("bob@example.com")

    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-alice")
    create = real_client.post("/channels", data={"name": "Alice Bank", "color": "#8a8a8a"})
    assert "Alice Bank" in create.text

    real_client.post("/logout")
    _oauth_login(real_client, monkeypatch, email="bob@example.com", provider_user_id="g-bob")

    expenses_page = real_client.get("/expenses")
    assert "Alice Bank" not in expenses_page.text


def test_account_page_requires_login(real_client: TestClient) -> None:
    response = real_client.get("/account", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_notify_cash_flow_warnings_checkbox_is_disabled(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test for #218: the checkbox was fully live/saveable with
    no visual indication it doesn't do anything yet, since email delivery
    hasn't shipped."""
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    page = real_client.get("/account", headers=FRAGMENT)
    match = re.search(r'<input[^>]*name="notify_cash_flow_warnings"[^>]*>', page.text)
    assert match is not None
    assert "disabled" in match.group()
    assert "Coming soon" in page.text


def _png_bytes() -> bytes:
    # Valid 1x1 transparent PNG.
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360606060000000050001a5f6454000000000"
        "49454e44ae426082"
    )


def test_update_profile_persists_all_fields(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post(
        "/account/profile",
        data={
            "display_name": "Alice Cooper",
            "currency_code": "USD",
            "timezone": "America/New_York",
            "notify_cash_flow_warnings": "on",
        },
    )
    assert response.status_code == 200
    assert "Profile updated" in response.text

    page = real_client.get("/account")
    assert 'value="Alice Cooper"' in page.text
    assert 'value="USD"' in page.text and "selected" in page.text
    assert "America/New_York" in page.text


def test_update_profile_unchecked_notify_box_is_saved_as_false(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    real_client.post(
        "/account/profile",
        data={"display_name": "", "currency_code": "PHP", "timezone": ""},
    )

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "alice@example.com")
        assert user is not None
        assert user.notify_cash_flow_warnings is False
        assert user.display_name is None
    finally:
        db.close()


def test_update_palette_persists_and_marks_selected(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post("/account/palette", data={"palette": "forest"})
    assert response.status_code == 200
    assert "Profile updated" in response.text
    assert 'class="palette-swatch selected"' in response.text

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "alice@example.com")
        assert user is not None
        assert user.palette == "forest"
    finally:
        db.close()

    # Also reflected in the <html data-palette="..."> attribute on the next
    # full page render -- see issue #170.
    page = real_client.get("/account")
    assert 'data-palette="forest"' in page.text


def test_signed_in_page_stores_the_account_palette_in_the_browser(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")
    real_client.post("/account/palette", data={"palette": "forest"})

    page = real_client.get("/account").text

    assert 'localStorage.setItem("palette", "forest")' in page
    # A swatch click updates it too, without waiting for a full page load.
    assert "localStorage.setItem('palette', 'sunset')" in page


def test_update_palette_rejects_unknown_value(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post("/account/palette", data={"palette": "neon"})
    assert response.status_code == 400
    assert "valid palette" in response.text

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "alice@example.com")
        assert user is not None
        assert user.palette == "ledger"
    finally:
        db.close()


def test_account_page_defaults_to_ledger_palette(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    page = real_client.get("/account")
    assert 'data-palette="ledger"' in page.text
    assert "Slate" in page.text
    assert "Forest" in page.text
    assert "Sunset" in page.text


def test_update_profile_rejects_invalid_currency(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post("/account/profile", data={"currency_code": "XXX", "timezone": ""})
    assert response.status_code == 400
    assert "valid currency" in response.text


def test_update_profile_rejects_invalid_timezone(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post(
        "/account/profile",
        data={"currency_code": "PHP", "timezone": "Not/A_Real_Zone"},
    )
    assert response.status_code == 400
    assert "valid timezone" in response.text


def test_upload_avatar_is_served_and_shown_in_rail(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    before = real_client.get("/account")
    assert 'src="/account/avatar"' not in before.text

    upload = real_client.post(
        "/account/avatar", files={"avatar": ("avatar.png", _png_bytes(), "image/png")}
    )
    assert upload.status_code == 200
    assert 'src="/account/avatar"' in upload.text

    avatar = real_client.get("/account/avatar")
    assert avatar.status_code == 200
    assert avatar.headers["content-type"] == "image/png"
    assert avatar.headers["x-content-type-options"] == "nosniff"
    assert avatar.content == _png_bytes()

    home = real_client.get("/")
    assert 'src="/account/avatar"' in home.text


def test_upload_avatar_rejects_non_image_files(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    response = real_client.post(
        "/account/avatar", files={"avatar": ("evil.txt", b"not an image", "text/plain")}
    )
    assert response.status_code == 400


def test_upload_oversized_avatar_still_rejected_server_side(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test for #166: the client-side size pre-check added to the
    avatar form's onchange handler is defense-in-depth only -- the server
    must still independently reject an oversized upload with a 400, even
    when it arrives as an htmx request (HX-Request header set), rather than
    trusting the browser to have already filtered it out. (The other half
    of #166's fix -- that this error now surfaces as a toast instead of a
    full-page navigation replacing the app shell with raw JSON -- is a
    client-side JS behavior that isn't observable via TestClient, since it
    doesn't execute htmx's response handling; verified separately in the
    browser.)"""
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    oversized = b"\xff" * (300 * 1024 + 1)
    response = real_client.post(
        "/account/avatar",
        files={"avatar": ("avatar.png", oversized, "image/png")},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 400
    assert "under 300KB" in response.json()["detail"]


def test_remove_avatar_falls_back_to_icon(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")
    real_client.post("/account/avatar", files={"avatar": ("avatar.png", _png_bytes(), "image/png")})

    removed = real_client.delete("/account/avatar")
    assert removed.status_code == 200
    assert 'src="/account/avatar"' not in removed.text

    missing = real_client.get("/account/avatar")
    assert missing.status_code == 404

    home = real_client.get("/")
    assert 'src="/account/avatar"' not in home.text


def test_reset_user_data_wipes_data_but_keeps_user_and_oauth_identity(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """crud.reset_user_data should delete every row the user owns (mirroring
    crud.delete_user_and_data), but -- unlike that function -- must leave the
    User row and their OAuthIdentity rows alone, since the whole point of a
    self-service reset (#239) is to keep the account and its login intact."""
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    db = TestingSessionLocal()
    try:
        user = crud.get_user_by_email(db, "alice@example.com")
        assert user is not None
        user_id = user.id
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Alice Bank"), user_id=user_id)
        goal = crud.create_goal(
            db, schemas.GoalCreate(name="Emergency fund", target=1000), user_id=user_id
        )
        crud.create_asset(db, schemas.AssetCreate(name="Laptop", amount=500), user_id=user_id)
        crud.create_credit_line(
            db,
            schemas.CreditLineCreate(name="Visa", limit=1000, used=0),
            user_id=user_id,
        )
        db.commit()
        channel_id = channel.id
        goal_id = goal.id
        identity = crud.get_oauth_identity(db, "google", "g-1")
        assert identity is not None
        identity_id = identity.id

        crud.reset_user_data(db, user_id)

        assert db.get(models.Channel, channel_id) is None
        assert db.get(models.Goal, goal_id) is None
        assert db.query(models.Asset).filter_by(user_id=user_id).count() == 0
        assert db.query(models.CreditLine).filter_by(user_id=user_id).count() == 0
        # The account and its login identity survive.
        assert db.get(models.User, user_id) is not None
        assert db.get(models.OAuthIdentity, identity_id) is not None
    finally:
        db.close()


def test_reset_data_route_keeps_user_logged_in_and_allows_recreating_data(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-1")

    created = real_client.post("/channels", data={"name": "Alice Bank", "color": "#8a8a8a"})
    assert "Alice Bank" in created.text

    response = real_client.post("/account/reset")
    assert response.status_code == 200
    assert "data has been reset" in response.text
    assert "Alice Bank" not in response.text

    # Still signed in -- no redirect to /login -- and free of leftover
    # FK/ownership weirdness from the wipe.
    account_page = real_client.get("/account")
    assert account_page.status_code == 200

    recreated = real_client.post("/channels", data={"name": "Fresh Start", "color": "#8a8a8a"})
    assert recreated.status_code == 200
    assert "Fresh Start" in recreated.text


def test_reset_data_does_not_touch_another_users_data(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_user("alice@example.com")
    _create_user("bob@example.com")

    _oauth_login(real_client, monkeypatch, email="bob@example.com", provider_user_id="g-bob")
    bob_channel = real_client.post("/channels", data={"name": "Bob Wallet", "color": "#8a8a8a"})
    assert "Bob Wallet" in bob_channel.text

    real_client.post("/logout")
    _oauth_login(real_client, monkeypatch, email="alice@example.com", provider_user_id="g-alice")
    real_client.post("/channels", data={"name": "Alice Bank", "color": "#8a8a8a"})

    reset_response = real_client.post("/account/reset")
    assert "Alice Bank" not in reset_response.text

    real_client.post("/logout")
    _oauth_login(real_client, monkeypatch, email="bob@example.com", provider_user_id="g-bob")
    bob_expenses_page = real_client.get("/expenses")
    assert "Bob Wallet" in bob_expenses_page.text


def test_reset_data_modal_markup_present_and_accessible(client: TestClient) -> None:
    """The dedicated reset-data confirmation modal (distinct from the shared
    confirm-modal/alert-modal, and from #delete-user-modal's email-based
    gate) should render with dialog semantics and a disabled-by-default
    confirm button -- see #239, mirroring #217's own modal test."""
    response = client.get("/account")
    assert response.status_code == 200
    html = response.text

    assert 'id="reset-data-modal"' in html
    assert 'role="dialog"' in html
    assert 'aria-labelledby="reset-data-modal-title"' in html
    assert 'aria-describedby="reset-data-modal-desc"' in html
    assert 'id="reset-data-modal-input"' in html
    assert 'id="reset-data-modal-confirm"' in html
    assert re.search(r'id="reset-data-modal-confirm"[^>]*disabled', html)
    assert "js-reset-data-trigger" in html


def test_account_page_has_reset_data_button_outside_routine_profile_edits(
    client: TestClient,
) -> None:
    response = client.get("/account", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Reset all my data" in response.text
    assert "Danger zone" in response.text
