"""Phone layout of sign-in, sign-up, Terms and setup (#276)."""

import re

from fastapi.testclient import TestClient

from app import crud, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, payout_id


def _start_setup() -> None:
    with TestingSessionLocal() as db:
        db.get_one(models.User, TEST_USER_ID).onboarding_completed_at = None
        db.commit()


def test_sign_up_without_a_key_says_to_open_the_invite_link(client: TestClient) -> None:
    page = client.get("/signup").text

    assert "Open your invite link to continue" in page
    assert 'data-key-valid="false"' in page
    # The same hint at every width, with no error beside it (#386).
    hint = page.split("Open your invite link to continue")[0].rsplit("<p", 1)[1]
    assert "md:hidden" not in hint
    assert "text-rust" not in page


def test_phone_sign_up_keeps_the_error_for_a_bad_key(client: TestClient) -> None:
    page = client.get("/signup?invite_key=nope").text

    assert 'data-key-valid="false"' in page
    assert "Open your invite link to continue" not in page
    assert "That invite key is invalid" in page


def test_phone_sign_up_moves_the_terms_above_the_buttons(client: TestClient) -> None:
    with TestingSessionLocal() as db:
        key = crud.create_signup_key(db).key

    page = client.get(f"/signup?invite_key={key}").text

    assert 'data-key-valid="true"' in page
    # Moved in the DOM, not only with CSS order, so Tab follows the screen.
    assert "js/signup.js" in page
    assert "form.prepend(terms)" in client.get("/static/js/signup.js").text
    # The server still renders the desktop order.
    assert page.index('formaction="/auth/google/start"') < page.index('name="terms_accepted"')


def test_phone_footer_links_and_terms_back_link(client: TestClient) -> None:
    for path in ("/login", "/signup"):
        assert "auth-footer-link" in client.get(path).text

    terms = client.get("/terms").text

    assert re.search(r'<a class="terms-back md:hidden[^>]*href="/signup">', terms)


def test_setup_channel_step_has_a_phone_header_and_featured_presets(client: TestClient) -> None:
    _start_setup()

    page = client.get("/expenses").text

    assert '<h1 class="onboard-title phone-only">Add a channel</h1>' in page
    assert page.count("preset-tile-featured") == 8
    assert f"Show all {len(crud.CHANNEL_PRESETS)} presets" in page


def test_setup_steps_post_to_the_usual_routes(client: TestClient) -> None:
    _start_setup()

    second = client.post("/channels", data={"name": "Bank", "color": "#123456"}).text

    assert '<h1 class="onboard-title phone-only">Set up a payout</h1>' in second
    assert "preset-more" not in second

    third = client.post("/payout-templates", data={"payout_day": "15", "income_amount": "100"}).text

    assert '<h1 class="onboard-title phone-only">Add a recurring bill</h1>' in third
    assert 'data-sheet-text="Add bill"' in third

    done = client.post(
        "/expenses",
        data={"name": "Rent", "amount": "50", "channel_id": "1", "payout_template_id": payout_id()},
    ).text

    assert "onboard-title" not in done
    assert 'data-sheet-text="Add bill"' not in done


def test_setup_steps_are_numbered_so_a_new_one_opens_at_the_top(client: TestClient) -> None:
    _start_setup()

    assert 'data-step="1"' in client.get("/expenses").text
    second = client.post("/channels", data={"name": "Bank", "color": "#123456"}).text
    assert 'data-step="2"' in second
