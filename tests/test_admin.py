import re
from collections.abc import Generator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import crud, schemas
from app.config import settings
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id


@pytest.fixture
def db() -> Generator[Session, None, None]:
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def as_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")


def test_non_admin_gets_404(client: TestClient) -> None:
    response = client.get("/admin")
    assert response.status_code == 404


def test_admin_can_view_dashboard(client: TestClient, as_admin: None) -> None:
    response = client.get("/admin")
    assert response.status_code == 200
    assert "Admin" in response.text
    assert "te**@example.com" in response.text


def test_admin_dashboard_masks_user_emails(client: TestClient, as_admin: None, db: Session) -> None:
    """Regression test: raw emails shouldn't leak into the admin dashboard's
    HTML anywhere -- the user list or the orphan-assignment dropdown --
    only the masked form should appear."""
    other = crud.create_user(db, "somebody@example.com")
    crud.create_channel(db, schemas.ChannelCreate(name="Orphan Wallet"), user_id=None)
    db.commit()
    other_id = other.id

    response = client.get("/admin")
    assert response.status_code == 200
    assert "test@example.com" not in response.text
    assert "somebody@example.com" not in response.text
    assert "te**@example.com" in response.text
    assert "so******@example.com" in response.text
    assert f'<option value="{other_id}">so******@example.com</option>' in response.text


def test_admin_dashboard_shows_orphan_counts(
    client: TestClient, as_admin: None, db: Session
) -> None:
    crud.create_channel(db, schemas.ChannelCreate(name="Orphan Wallet"), user_id=None)

    response = client.get("/admin")
    assert response.status_code == 200
    assert "channels" in response.text


def test_admin_expense_count_includes_one_time_expenses(
    client: TestClient, as_admin: None, db: Session
) -> None:
    """Regression test for #213: the admin dashboard's per-user "Expenses"
    count only counted recurring Expense rows, silently undercounting a
    user's real activity."""
    channel = crud.create_channel(db, schemas.ChannelCreate(name="Payroll"), TEST_USER_ID)
    crud.create_expense(
        db,
        schemas.ExpenseCreate(
            payout_template_id=int(payout_id()), name="Rent", amount=100, channel_id=channel.id
        ),
        TEST_USER_ID,
    )
    crud.create_one_time_expense(
        db,
        schemas.OneTimeExpenseCreate(
            payout_template_id=int(payout_id()),
            name="Vet Visit",
            amount=50,
            channel_id=channel.id,
            date=date(2026, 9, 10),
        ),
        TEST_USER_ID,
    )
    db.commit()

    response = client.get("/admin")
    assert response.status_code == 200
    rows = crud.list_users_for_admin(db)
    row = next(r for r in rows if r["user"].id == TEST_USER_ID)
    assert row["expense_count"] == 2


def test_delete_user_removes_their_data(client: TestClient, as_admin: None, db: Session) -> None:
    other = crud.create_user(db, "other@example.com")
    channel = crud.create_channel(
        db, schemas.ChannelCreate(name="Other's Wallet"), user_id=other.id
    )
    db.commit()
    other_id = other.id
    channel_id = channel.id

    response = client.post(f"/admin/users/{other_id}/delete")
    assert response.status_code == 200
    # The delete happened on a different Session (the request's), so this
    # session's identity map still holds pre-delete instances -- force it to
    # re-query rather than serve stale cached objects.
    db.expire_all()
    assert crud.get_user_by_email(db, "other@example.com") is None
    assert db.get(type(channel), channel_id) is None


def test_delete_user_button_opens_stronger_confirmation_modal(
    client: TestClient, as_admin: None, db: Session
) -> None:
    """Regression test for #217: the user-delete button must no longer use
    the generic one-click hx-confirm dialog (shared with every other delete
    button in the app) -- it should instead carry the data-* attributes the
    dedicated #delete-user-modal JS (base.html) reads to gate the delete
    button on a typed-email match."""
    other = crud.create_user(db, "other@example.com")
    db.commit()
    other_id = other.id
    masked = crud.mask_email("other@example.com")

    response = client.get("/admin")
    assert response.status_code == 200
    html = response.text

    # The row's trigger button opens the dedicated modal instead of using
    # hx-confirm/hx-post directly.
    assert "js-delete-user-trigger" in html
    assert f'data-user-id="{other_id}"' in html
    assert f'data-user-email="{masked}"' in html
    assert f'hx-post="/admin/users/{other_id}/delete"' not in html
    assert f"Delete {masked} and all of their data" not in html


def test_delete_user_modal_markup_present_and_accessible(
    client: TestClient, as_admin: None
) -> None:
    """The dedicated delete-user-account modal (distinct from the shared
    confirm-modal/alert-modal) should render with dialog semantics, a
    disabled-by-default confirm button, and the typed-confirmation input --
    see #217, and #77/#78/#79 for the accessibility pattern it must follow."""
    response = client.get("/admin")
    assert response.status_code == 200
    html = response.text

    assert 'id="delete-user-modal"' in html
    assert 'role="dialog"' in html
    assert 'aria-modal="true"' in html
    assert 'aria-labelledby="delete-user-modal-title"' in html
    assert 'aria-describedby="delete-user-modal-desc"' in html
    assert 'id="delete-user-modal-email"' in html
    assert 'id="delete-user-modal-input"' in html
    # Confirm button starts disabled -- only client-side JS (live on input)
    # enables it once the typed text matches the target email exactly.
    assert 'id="delete-user-modal-confirm"' in html
    assert re.search(r'id="delete-user-modal-confirm"[^>]*disabled', html)


def test_delete_user_who_owns_an_expense_category_does_not_500(
    client: TestClient, as_admin: None, db: Session
) -> None:
    """Regression test: delete_user_and_data's per-model cleanup loop never
    deleted ExpenseCategory rows before deleting the User, so a user who'd
    created any category hit an unhandled IntegrityError on Postgres
    (ExpenseCategory.user_id is a real FK; SQLite, used in tests via
    create_all, doesn't enforce it the same way, which is why this needs its
    own explicit assertion rather than relying on a bare "doesn't crash")."""
    other = crud.create_user(db, "other@example.com")
    category = crud.create_expense_category(
        db, schemas.ExpenseCategoryCreate(name="Repairs"), user_id=other.id
    )
    db.commit()
    other_id = other.id
    category_id = category.id

    response = client.post(f"/admin/users/{other_id}/delete")
    assert response.status_code == 200
    db.expire_all()
    assert crud.get_user_by_email(db, "other@example.com") is None
    assert db.get(type(category), category_id) is None


def test_admin_cannot_delete_own_account(client: TestClient, as_admin: None) -> None:
    response = client.post(f"/admin/users/{TEST_USER_ID}/delete")
    assert response.status_code == 400


def test_delete_nonexistent_user_404s(client: TestClient, as_admin: None) -> None:
    response = client.post("/admin/users/999999/delete")
    assert response.status_code == 404


def test_create_and_revoke_signup_key(client: TestClient, as_admin: None, db: Session) -> None:
    response = client.post("/admin/signup-keys", data={"max_uses": "3", "expires_days": ""})
    assert response.status_code == 200
    keys = crud.list_signup_keys(db)
    assert len(keys) == 1
    assert keys[0].max_uses == 3

    revoke_response = client.post(f"/admin/signup-keys/{keys[0].id}/revoke")
    assert revoke_response.status_code == 200
    assert crud.list_signup_keys(db) == []


def test_active_signup_key_shows_copy_link_with_full_signup_url(
    client: TestClient, as_admin: None, db: Session
) -> None:
    client.post("/admin/signup-keys", data={"max_uses": "1", "expires_days": ""})
    key = crud.list_signup_keys(db)[0]

    response = client.get("/admin")
    assert response.status_code == 200
    assert f'data-copy-text="http://testserver/signup?invite_key={key.key}"' in response.text
    assert "js-copy-link" in response.text


def test_revoke_nonexistent_key_404s(client: TestClient, as_admin: None) -> None:
    response = client.post("/admin/signup-keys/999999/revoke")
    assert response.status_code == 404


def test_assign_orphans_moves_rows_to_target_user(
    client: TestClient, as_admin: None, db: Session
) -> None:
    crud.create_channel(db, schemas.ChannelCreate(name="Orphan Wallet"), user_id=None)
    db.commit()

    response = client.post(
        "/admin/orphans/channels/assign", data={"target_user_id": str(TEST_USER_ID)}
    )
    assert response.status_code == 200
    channels = crud.list_channels(db, TEST_USER_ID)
    assert any(c.name == "Orphan Wallet" for c in channels)


def test_assign_orphans_moves_expense_categories(
    client: TestClient, as_admin: None, db: Session
) -> None:
    """Regression test for #215: ExpenseCategory was missing from
    ORPHANABLE_MODELS despite user_id being nullable like every other
    orphanable model, so an orphaned category could never be reassigned."""
    crud.create_expense_category(
        db, schemas.ExpenseCategoryCreate(name="Orphan Category"), user_id=None
    )
    db.commit()

    response = client.post(
        "/admin/orphans/expense_categories/assign", data={"target_user_id": str(TEST_USER_ID)}
    )
    assert response.status_code == 200
    categories = crud.list_expense_categories(db, TEST_USER_ID)
    assert any(c.name == "Orphan Category" for c in categories)


def test_assign_orphans_unknown_table_404s(client: TestClient, as_admin: None) -> None:
    response = client.post(
        "/admin/orphans/not_a_real_table/assign", data={"target_user_id": str(TEST_USER_ID)}
    )
    assert response.status_code == 404


def test_assign_orphans_unknown_user_404s(client: TestClient, as_admin: None) -> None:
    response = client.post("/admin/orphans/channels/assign", data={"target_user_id": "999999"})
    assert response.status_code == 404
