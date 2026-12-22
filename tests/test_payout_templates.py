import re
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app import crud, models, schemas
from app.crud import _most_recent_monthly_occurrence
from tests.conftest import TEST_USER_ID, TestingSessionLocal


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_create_payout_template(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": "36100.46",
            "receiving_channel_id": channel_id,
            "payout_day": "15",
        },
    )
    assert response.status_code == 200
    assert "15th" in response.text
    assert "36100" in response.text


def test_create_payout_template_with_no_channel(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert response.status_code == 200
    assert "30th" in response.text


def test_create_payout_template_rejects_duplicate_payout_day(client: TestClient) -> None:
    """Regression test for #212: two payout templates sharing a payout_day
    used to be allowed and were indistinguishable everywhere they render
    (both "15th")."""
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200

    second = client.post(
        "/payout-templates",
        data={"income_amount": "500", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert second.status_code == 409
    assert "already have a payout template on the 15th" in second.json()["detail"]


def test_update_payout_template_rejects_duplicate_payout_day(client: TestClient) -> None:
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    channel_id = _create_channel(client, "BPI")
    client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    other = client.post(
        "/payout-templates",
        data={"income_amount": "500", "receiving_channel_id": channel_id, "payout_day": "30"},
    )
    # Payout templates render ordered by payout_day, so the 30th-of-month
    # template just created is the *last* "/payout-templates/{id}" match,
    # not the first.
    matches = re.findall(r"/payout-templates/(\d+)", other.text)
    assert matches
    other_payout_template_id = matches[-1]

    response = client.patch(
        f"/payout-templates/{other_payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 409
    assert "already have a payout template on the 15th" in response.json()["detail"]


def test_update_payout_template_keeping_its_own_payout_day_is_not_a_duplicate(
    client: TestClient,
) -> None:
    """Editing a payout template without changing its payout_day must not
    trip the uniqueness check against itself."""
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 200
    assert "2000" in response.text


def test_create_payout_template_rejects_missing_payout_day(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": ""},
    )
    assert response.status_code == 422


def test_create_payout_template_rejects_out_of_range_payout_day(client: TestClient) -> None:
    for day in ("0", "32"):
        response = client.post(
            "/payout-templates",
            data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": day},
        )
        assert response.status_code == 422


def test_create_payout_template_rejects_negative_income(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "-100", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert response.status_code == 422


def test_update_payout_template_rejects_negative_income(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "-2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 422


def test_update_payout_template_rejects_missing_payout_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id},
    )
    assert response.status_code == 422


def test_update_payout_template_income(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "2000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    assert response.status_code == 200
    assert "2000" in response.text


def test_update_payout_template_day(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    response = client.patch(
        f"/payout-templates/{payout_template_id}",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "20"},
    )
    assert response.status_code == 200
    assert "20th" in response.text


def test_delete_empty_payout_template_succeeds(client: TestClient) -> None:
    create = client.post(
        "/payout-templates",
        data={"income_amount": "0", "receiving_channel_id": "", "payout_day": "22"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)
    assert f'/cycles/{payout_template_id}/history"' in create.text

    response = client.delete(f"/payout-templates/{payout_template_id}")
    assert response.status_code == 200
    assert f'/cycles/{payout_template_id}/history"' not in response.text


def test_delete_payout_template_with_expense_in_use_succeeds(client: TestClient) -> None:
    """Regression guard for #240 phase 4: Expense no longer ties to a
    PayoutTemplate at all, so a recurring expense must never block deleting
    one -- this is the inverse of the old (now-removed) in-use rejection."""
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    client.post(
        "/expenses",
        data={"name": "Rent", "amount": "5000", "channel_id": channel_id},
    )

    response = client.delete(f"/payout-templates/{payout_template_id}")
    assert response.status_code == 200
    assert f'id="edit-payout-template-form-{payout_template_id}"' not in response.text


def test_delete_payout_template_with_closed_cycle_history_is_rejected(client: TestClient) -> None:
    """Regression test: closing a cycle is permanent (no route ever deletes a
    ClosedCycle), so a payout template that's been closed at least once must
    stay undeletable even after everything else referencing it is removed --
    otherwise db.delete(payout_template) hits an unhandled IntegrityError,
    since ClosedCycle.cycle_id is a NOT NULL FK with no cascade."""
    channel_id = _create_channel(client, "BPI")
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    closed = client.post(f"/cycles/{payout_template_id}/history")
    assert closed.status_code == 200

    response = client.delete(f"/payout-templates/{payout_template_id}")
    assert response.status_code == 409
    assert "permanent" in response.json()["detail"]


# --- Overdue-hint (payout_day) -----------------------------------------------
# Regression coverage for #134. `_most_recent_monthly_occurrence` is tested
# directly (pure function, no monkeypatching needed) for the calendar edge
# cases; the router-level tests use `today.day` itself as the payout_day so
# "is this overdue" is deterministic regardless of what day the suite runs on
# -- `_most_recent_monthly_occurrence` always returns a date <= today by
# construction, so payout_day == today.day always resolves to "occurred
# today", which is exactly the boundary case worth covering anyway.


def test_most_recent_monthly_occurrence_same_day() -> None:
    assert _most_recent_monthly_occurrence(15, date(2026, 6, 15)) == date(2026, 6, 15)


def test_most_recent_monthly_occurrence_earlier_this_month() -> None:
    assert _most_recent_monthly_occurrence(5, date(2026, 6, 20)) == date(2026, 6, 5)


def test_most_recent_monthly_occurrence_not_yet_this_month_falls_back_to_last_month() -> None:
    assert _most_recent_monthly_occurrence(25, date(2026, 6, 5)) == date(2026, 5, 25)


def test_most_recent_monthly_occurrence_clamps_to_shorter_month() -> None:
    # February 2026 (not a leap year) has 28 days -- day 31 clamps to the 28th.
    assert _most_recent_monthly_occurrence(31, date(2026, 2, 28)) == date(2026, 2, 28)
    # Asking on March 5th, before March's own 31st has occurred, falls back
    # to February's clamped occurrence, not March 31st.
    assert _most_recent_monthly_occurrence(31, date(2026, 3, 5)) == date(2026, 2, 28)


def test_most_recent_monthly_occurrence_wraps_year_boundary() -> None:
    assert _most_recent_monthly_occurrence(31, date(2026, 1, 5)) == date(2025, 12, 31)


def test_payout_template_shows_overdue_dot_once_payday_has_passed(client: TestClient) -> None:
    today = datetime.now(UTC).date()
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": "1000",
            "receiving_channel_id": "",
            "payout_day": str(today.day),
        },
    )
    assert response.status_code == 200
    assert "overdue-dot" in response.text


def test_closing_a_cycle_clears_the_overdue_dot(client: TestClient) -> None:
    today = datetime.now(UTC).date()
    create = client.post(
        "/payout-templates",
        data={
            "income_amount": "1000",
            "receiving_channel_id": "",
            "payout_day": str(today.day),
        },
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)
    assert "overdue-dot" in create.text

    close = client.post(f"/cycles/{payout_template_id}/history")
    assert close.status_code == 200

    index = client.get("/expenses")
    assert "overdue-dot" not in index.text


def test_cycle_history_link_is_htmx_boosted(client: TestClient) -> None:
    """Regression test for #135: the link fell through to a full browser
    navigation instead of an htmx swap, since #page-content itself isn't
    boosted (only #rail/#tabbar/#more-sheet-overlay are) -- see
    app/templates/base.html."""
    create = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    payout_template_id = match.group(1)

    href = f'href="/cycles/{payout_template_id}/history"'
    assert href in create.text
    link_tag = re.search(rf"<a[^>]*{re.escape(href)}[^>]*>", create.text, re.DOTALL)
    assert link_tag is not None
    assert 'hx-boost="true"' in link_tag.group()
    assert 'hx-target="#page-content"' in link_tag.group()
    assert 'hx-swap="innerHTML"' in link_tag.group()
    assert 'hx-push-url="true"' in link_tag.group()


# --- Payout-template-count enforcement (#191) --------------------------------


def test_create_payout_template_rejects_once_cap_is_reached(client: TestClient) -> None:
    # A fresh user's payouts_per_month defaults to 1.
    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200

    second = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert second.status_code == 409
    assert "payout" in second.json()["detail"]


def test_update_payouts_per_month_allows_creating_more_payout_templates(
    client: TestClient,
) -> None:
    raise_cap = client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    assert raise_cap.status_code == 200
    assert re.search(r'name="payouts_per_month"[^>]*value="2"', raise_cap.text) is not None

    first = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert first.status_code == 200
    second = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "30"},
    )
    assert second.status_code == 200


def test_update_payouts_per_month_rejects_less_than_one(client: TestClient) -> None:
    response = client.patch("/payout-templates/count", data={"payouts_per_month": "0"})
    assert response.status_code == 422


def test_add_payout_template_button_disabled_once_cap_is_reached(client: TestClient) -> None:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": "", "payout_day": "15"},
    )
    assert re.search(r'id="add-payout-template-trigger"[^>]*disabled', response.text) is not None


def test_payouts_per_month_is_isolated_per_user() -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_user = crud.get_user(db, other_user_id)
        assert other_user is not None
        crud.update_payouts_per_month(db, other_user, 5)

        # The default test user's own cap (1) is unaffected by the other
        # user's cap (5).
        test_user = crud.get_user(db, TEST_USER_ID)
        assert test_user is not None
        assert test_user.payouts_per_month == 1

        crud.create_payout_template(db, schemas.PayoutTemplateCreate(payout_day=15), TEST_USER_ID)
        with pytest.raises(crud.PayoutTemplateCapExceededError):
            crud.create_payout_template(
                db, schemas.PayoutTemplateCreate(payout_day=30), TEST_USER_ID
            )
    finally:
        db.close()
