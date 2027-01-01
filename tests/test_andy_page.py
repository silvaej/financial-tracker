from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import crud, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal


@pytest.fixture
def db() -> Session:
    return TestingSessionLocal()


def _setup(db: Session, freeze_today: Callable[[date], None]) -> int:
    """₱10,000 in a wallet and ₱5,000 arriving on the 28th, with nothing owed."""
    freeze_today(date(2026, 9, 20))
    channel = crud.create_channel(db, schemas.ChannelCreate(name="Wallet"), TEST_USER_ID)
    channel.current_amount = 10000
    db.commit()
    data = schemas.PayoutTemplateCreate(
        payout_day=28, income_amount=5000, receiving_channel_id=channel.id
    )
    crud.create_payout_template(db, data, TEST_USER_ID)
    return channel.id


def _check(client: TestClient, channel_id: int, price: str, name: str = "Shoes") -> str:
    response = client.post(
        "/andy/check", data={"name": name, "price": price, "channel_id": str(channel_id)}
    )
    assert response.status_code == 200
    return response.text


def test_page_has_the_banner_name_and_navigation(
    client: TestClient, db: Session, freeze_today: Callable[[date], None]
) -> None:
    _setup(db, freeze_today)
    html = client.get("/andy").text
    assert "Andy is an AI.</strong> It isn't a licensed financial advisor" in html
    assert 'aria-label="Andy, AI assistant"' in html
    assert "What I'm looking at" in html and "Safe to spend" in html and "₱15,000.00" in html
    # In the rail after Goals, and so first in the phone's More sheet.
    assert html.index('href="/goals"') < html.index('href="/andy"') < html.index('href="/credit"')
    assert "<html" not in client.get("/andy", headers={"HX-Request": "true"}).text


@pytest.mark.parametrize(
    ("price", "title", "left", "action"),
    [
        ("1,000", "Yes, you can afford it", "₱14,000.00", "Add as expense"),
        ("14,500", "Yes, but it’s tight", "₱500.00", "Add as expense"),
        ("20,000", "Not right now", "₱5,000.00", "Save as a goal"),
    ],
)
def test_the_three_answers(
    client: TestClient,
    db: Session,
    freeze_today: Callable[[date], None],
    price: str,
    title: str,
    left: str,
    action: str,
) -> None:
    html = _check(client, _setup(db, freeze_today), price)
    assert title in html and left in html and action in html
    assert "Paying with Wallet" in html and "Until your Oct 28 payout" in html


def test_add_as_expense_and_save_as_goal_carry_the_purchase(
    client: TestClient, db: Session, freeze_today: Callable[[date], None]
) -> None:
    wallet = _setup(db, freeze_today)
    template = crud.list_payout_templates(db, TEST_USER_ID)[0].id
    yes = _check(client, wallet, "1,000")
    assert (
        f"/expenses?add=one-time-expense&amp;name=Shoes&amp;amount=1000.00&amp;channel_id={wallet}"
        f"&amp;payout_template_id={template}&amp;date=2026-09-20" in yes
    )
    no = _check(client, wallet, "20,000")
    assert "/goals?add=goal&amp;name=Shoes&amp;target=20000.00&amp;months=6" in no


def test_a_name_is_escaped(
    client: TestClient, db: Session, freeze_today: Callable[[date], None]
) -> None:
    html = _check(client, _setup(db, freeze_today), "10", name="<script>x</script>")
    assert "<script>x" not in html and "&lt;script&gt;x" in html


def test_bad_input_and_foreign_accounts_are_refused(
    client: TestClient, db: Session, freeze_today: Callable[[date], None]
) -> None:
    wallet = _setup(db, freeze_today)
    other = crud.create_user(db, "other@example.com").id
    theirs = crud.create_channel(db, schemas.ChannelCreate(name="Theirs"), other).id

    for data, status in [
        ({"name": "", "price": "10", "channel_id": str(wallet)}, 422),
        ({"name": "A", "price": "0", "channel_id": str(wallet)}, 422),
        ({"name": "A", "price": "1,5", "channel_id": str(wallet)}, 422),
        ({"name": "A", "price": "10", "channel_id": str(theirs)}, 404),
    ]:
        assert client.post("/andy/check", data=data).status_code == status
    assert client.post("/andy/settings", data={"spend": [str(theirs)]}).status_code == 404


def test_choosing_spending_accounts_answers_again(
    client: TestClient, db: Session, freeze_today: Callable[[date], None]
) -> None:
    wallet = _setup(db, freeze_today)
    spare = crud.create_channel(db, schemas.ChannelCreate(name="Spare"), TEST_USER_ID)
    spare.current_amount = 50000
    db.commit()

    html = client.post(
        "/andy/settings",
        data={
            "spend": [str(wallet)],
            "name": "Shoes",
            "price": "20000.00",
            "channel_id": str(wallet),
        },
    ).text
    assert "Not right now" in html and "₱15,000.00" in html
    assert crud.spending_prefs(db, TEST_USER_ID) == {wallet: True, spare.id: False}


def test_without_a_payout_there_is_no_answer(client: TestClient, db: Session) -> None:
    channel = crud.create_channel(db, schemas.ChannelCreate(name="Wallet"), TEST_USER_ID)
    html = client.get("/andy").text
    assert "I need a payout to work this out." in html and "data-andy-blocked" in html
    response = client.post(
        "/andy/check", data={"name": "A", "price": "10", "channel_id": str(channel.id)}
    )
    assert response.status_code == 409
