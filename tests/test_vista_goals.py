from datetime import date

from fastapi.testclient import TestClient

from app.vista import records, shares
from tests.conftest import TEST_USER_ID, TestingSessionLocal
from tests.test_vista_bills import add_account, owed, three_members
from tests.test_vista_membership import join, make_user, make_vista

SEPTEMBER = date(2026, 9, 1)


def add_goal(client: TestClient, vista_id: int, account_id: int, target: str = "36,000") -> int:
    response = client.post(
        f"/vista/{vista_id}/goals",
        data={
            "name": "Vacation",
            "target": target,
            "monthly": "3,000",
            "account_id": str(account_id),
        },
    )
    assert response.status_code == 200, response.text
    with TestingSessionLocal() as db:
        return shares.items(db, vista_id, SEPTEMBER, "goal")[-1].id


def test_a_goal_is_split_and_paced(client: TestClient) -> None:
    vista_id, members = three_members()
    add_goal(client, vista_id, add_account(client, vista_id))

    page = client.get(f"/vista/{vista_id}/goals").text

    assert "₱3,000.00 a month · ₱1,000.00 each" in page
    assert "On track for August 2027" in page
    assert "September not sent" in page
    assert [owed(vista_id)[m] for m in members] == [100000] * 3


def test_a_goal_asks_for_no_more_than_its_target(client: TestClient) -> None:
    vista_id = make_vista()
    add_goal(client, vista_id, add_account(client, vista_id), target="500")

    assert sum(owed(vista_id).values()) == 50000


def test_any_member_can_change_and_remove_a_goal(client: TestClient) -> None:
    jamie = make_user("Jamie")
    vista_id = make_vista(jamie)
    join(vista_id, TEST_USER_ID)
    account = add_account(client, vista_id)
    goal = add_goal(client, vista_id, account)

    page = client.patch(
        f"/vista/{vista_id}/goals/{goal}",
        data={"name": "Trip", "target": "40,000", "monthly": "4,000", "account_id": str(account)},
    ).text
    assert "Trip" in page

    assert "No shared goals yet" in client.delete(f"/vista/{vista_id}/goals/{goal}").text


def test_a_goals_money_does_not_count_as_free_for_bills(client: TestClient) -> None:
    vista_id = make_vista()
    account = add_account(client, vista_id, balance="100")
    add_goal(client, vista_id, account)

    with TestingSessionLocal() as db:
        row = records.account(db, vista_id, account)
        assert records.free(db, row) == records.balance(db, row) == 10000
