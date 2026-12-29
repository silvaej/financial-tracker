import re

from fastapi.testclient import TestClient

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal

# Without the app shell, whose loading skeletons repeat page text.
FRAGMENT = {"HX-Request": "true"}


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(rf'value="{re.escape(name)}">.*?/channels/(\d+)"', response.text, re.DOTALL)
    assert match is not None
    return match.group(1)


def _create_payout_template(client: TestClient, income: str, channel_id: str) -> str:
    response = client.post(
        "/payout-templates",
        data={"income_amount": income, "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def _board_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-payout-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_current_amount_defaults_to_zero_and_renders(client: TestClient) -> None:
    response = client.get("/expenses", headers=FRAGMENT)
    assert response.status_code == 200
    assert "Actual balance" in response.text


def test_update_channel_sets_current_amount(client: TestClient) -> None:
    channel_id = _create_channel(client, "Maya Wallet")

    response = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Maya Wallet", "color": "#8a8a8a", "current_amount": "500.25"},
    )
    assert response.status_code == 200
    assert "500.25" in response.text

    db = TestingSessionLocal()
    try:
        channel = db.get(models.Channel, int(channel_id))
        assert channel is not None
        assert float(channel.current_amount) == 500.25
    finally:
        db.close()


def test_current_amount_seeds_carry_in_for_first_period(client: TestClient) -> None:
    channel_id = _create_channel(client, "Maya Wallet")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "Maya Wallet", "color": "#8a8a8a", "current_amount": "500"},
    )
    _create_payout_template(client, "1000", channel_id)
    board_id = _board_id(client)
    # Balance text only renders for a channel placed on the canvas -- the
    # toolbox items (unplaced channels) don't show it.
    client.post(
        f"/channels/{channel_id}/placement",
        data={"payout_id": board_id, "x": "0", "y": "0"},
    )

    live = client.get("/cashflow")
    assert live.status_code == 200
    # 500 (Actual baseline) + 1000 (this month's income) = 1500.
    assert "1,500.00" in live.text


def test_current_amount_edit_is_isolated_per_user() -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        other_channel_id = other_channel.id

        result = crud.update_channel(
            db,
            other_channel_id,
            schemas.ChannelUpdate(name="Hijacked", color="#000000", current_amount=999),
            TEST_USER_ID,
        )
        assert result is None

        untouched = db.get(models.Channel, other_channel_id)
        assert untouched is not None
        assert untouched.name == "Someone Else's Wallet"
        assert float(untouched.current_amount) == 0.0
    finally:
        db.close()
