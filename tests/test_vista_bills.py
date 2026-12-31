from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import models
from app.vista import core, records, shares
from tests.conftest import TEST_USER_ID, TestingSessionLocal
from tests.test_vista_membership import join, make_user, make_vista, member_id

SEPTEMBER = date(2026, 9, 1)


def add_account(
    client: TestClient, vista_id: int, name: str = "BPI Joint", balance: str = "0"
) -> int:
    response = client.post(
        f"/vista/{vista_id}/accounts",
        data={"name": name, "account_type": "Bank", "holder_id": "", "balance": balance},
    )
    assert response.status_code == 200
    with TestingSessionLocal() as db:
        return records.accounts(db, vista_id)[-1].id


def add_bill(
    client: TestClient,
    vista_id: int,
    account_id: int,
    name: str = "Rent",
    amount: str = "18,000",
    day: int = 25,
    extra: dict[str, str] | None = None,
) -> int:
    data = {"name": name, "due_day": str(day), "account_id": str(account_id), "amount": amount}
    response = client.post(f"/vista/{vista_id}/bills", data=data | (extra or {}))
    assert response.status_code == 200, response.text
    with TestingSessionLocal() as db:
        return max(i.id for i in shares.items(db, vista_id, date(2027, 1, 1), "bill"))


def owed(vista_id: int, month: date = SEPTEMBER) -> dict[int, int]:
    with TestingSessionLocal() as db:
        return {m: s.total for m, s in shares.standings(db, vista_id, month).items()}


def three_members() -> tuple[int, list[int]]:
    vista_id = make_vista()
    users = [TEST_USER_ID, make_user("Jamie"), make_user("Sam")]
    for user in users[1:]:
        join(vista_id, user)
    return vista_id, [member_id(vista_id, u) for u in users]


def test_leftover_centavos_go_by_joining_order(client: TestClient) -> None:
    vista_id, members = three_members()
    add_bill(client, vista_id, add_account(client, vista_id), amount="100.00")

    assert [owed(vista_id)[m] for m in members] == [3334, 3333, 3333]


def test_the_bills_page_lists_each_share(client: TestClient) -> None:
    vista_id, _ = three_members()
    add_bill(client, vista_id, add_account(client, vista_id, balance="7,800"))

    page = client.get(f"/vista/{vista_id}/bills").text

    assert "Equal · 3 ways" in page
    assert "₱6,000.00" in page
    assert "Short ₱10,200.00" in page
    assert "Only you, the owner, can mark a bill paid" in page


def test_a_member_can_add_bills_but_not_mark_them_paid(client: TestClient) -> None:
    jamie = make_user("Jamie")
    vista_id = make_vista(jamie)
    join(vista_id, TEST_USER_ID)
    account = add_account(client, vista_id, balance="20,000")
    bill = add_bill(client, vista_id, account)

    response = client.post(f"/vista/{vista_id}/bills/{bill}/paid", data={"month": "2026-09-01"})

    assert response.status_code == 422
    assert (
        client.post(
            f"/vista/{vista_id}/accounts/{account}/correct", data={"balance": "1"}
        ).status_code
        == 422
    )


def test_paying_takes_the_bill_off_the_balance(client: TestClient) -> None:
    vista_id = make_vista()
    account = add_account(client, vista_id, balance="20,000")
    bill = add_bill(client, vista_id, account)
    paid = f"/vista/{vista_id}/bills/{bill}/paid"

    assert "Paid ✓" in client.post(paid, data={"month": "2026-09-01"}).text
    page = client.get(f"/vista/{vista_id}/accounts?account={account}").text
    assert "₱2,000.00" in page
    assert "Rent paid" in page

    client.post(paid, data={"month": "2026-09-01", "paid": "false"})
    assert "Rent paid" not in client.get(f"/vista/{vista_id}/accounts?account={account}").text


def test_a_bill_cannot_be_paid_without_the_money(client: TestClient) -> None:
    vista_id = make_vista()
    bill = add_bill(client, vista_id, add_account(client, vista_id, balance="5"))

    response = client.post(f"/vista/{vista_id}/bills/{bill}/paid", data={"month": "2026-09-01"})

    assert response.status_code == 422
    assert "enough" in response.json()["detail"]


def test_a_correction_records_the_difference(client: TestClient) -> None:
    vista_id = make_vista()
    account = add_account(client, vista_id, balance="100")

    page = client.post(f"/vista/{vista_id}/accounts/{account}/correct", data={"balance": "85"}).text

    assert "Correction" in page
    assert "Balance corrected" in page
    assert "₱85.00" in page


def test_a_fixed_split_must_cover_the_bill(client: TestClient) -> None:
    vista_id, (me, jamie, sam) = three_members()
    account = add_account(client, vista_id)

    response = client.post(
        f"/vista/{vista_id}/bills",
        data={
            "name": "Rent",
            "due_day": "25",
            "account_id": str(account),
            "amount": "100",
            "split": "fixed",
            f"fixed_{me}": "50",
            f"fixed_{jamie}": "30",
            f"fixed_{sam}": "10",
        },
    )

    assert response.status_code == 422
    assert "10.00 short of the bill" in response.json()["detail"]
    with TestingSessionLocal() as db:
        assert shares.items(db, vista_id, SEPTEMBER) == []


def test_a_bills_own_split_waits_for_everyone(client: TestClient) -> None:
    vista_id, (me, jamie, sam) = three_members()
    account = add_account(client, vista_id)
    add_bill(
        client,
        vista_id,
        account,
        amount="100",
        extra={"split": "fixed"}
        | {
            f"fixed_{me}": "50",
            f"fixed_{jamie}": "30",
            f"fixed_{sam}": "20",
        },
    )
    october = date(2026, 10, 1)
    assert owed(vista_id, october)[me] == 3334

    with TestingSessionLocal() as db:
        split = shares.pending_splits(db, vista_id)[0]
        for member in (jamie, sam):
            user_id = db.get(models.VistaMember, member).user_id  # type: ignore[union-attr]
            assert user_id is not None
            shares.answer(db, vista_id, user_id, split.id, True)

    assert owed(vista_id, october) == {me: 5000, jamie: 3000, sam: 2000}
    assert owed(vista_id, SEPTEMBER)[me] == 3334


def test_removing_a_bill_takes_it_out_of_the_shares(client: TestClient) -> None:
    vista_id = make_vista()
    bill = add_bill(client, vista_id, add_account(client, vista_id))

    client.delete(f"/vista/{vista_id}/bills/{bill}")

    assert sum(owed(vista_id).values()) == 0
    assert "No shared bills yet" in client.get(f"/vista/{vista_id}/bills").text


def test_a_leavers_part_is_uncovered_until_the_rest_accept(client: TestClient) -> None:
    vista_id, (me, jamie, sam) = three_members()
    add_bill(client, vista_id, add_account(client, vista_id), amount="90")

    with TestingSessionLocal() as db:
        sam_user = db.get(models.VistaMember, sam).user_id  # type: ignore[union-attr]
        jamie_user = db.get(models.VistaMember, jamie).user_id  # type: ignore[union-attr]
        assert sam_user is not None
        assert jamie_user is not None
        core.leave(db, vista_id, sam_user)
    assert owed(vista_id) == {me: 3000, jamie: 3000}

    with TestingSessionLocal() as db:
        split = shares.pending_splits(db, vista_id)[0]
        shares.answer(db, vista_id, TEST_USER_ID, split.id, True)
        shares.answer(db, vista_id, jamie_user, split.id, True)
    assert owed(vista_id, date(2026, 10, 1)) == {me: 4500, jamie: 4500}


@pytest.mark.parametrize("path", ["", "/bills", "/accounts", "/members"])
def test_every_vista_page_renders(client: TestClient, signed_in: None, path: str) -> None:
    vista_id, _ = three_members()
    account = add_account(client, vista_id, balance="10")
    add_bill(client, vista_id, account)

    response = client.get(f"/vista/{vista_id}{path}")

    assert response.status_code == 200
    assert 'id="vista-page"' in response.text


def test_another_vistas_records_are_not_found(client: TestClient) -> None:
    mine = make_vista()
    theirs = make_vista(make_user("Jamie"), "Other")
    with TestingSessionLocal() as db:
        account = models.VistaAccount(vista_id=theirs, name="Theirs", account_type="Bank")
        db.add(account)
        db.commit()
        account_id = account.id

    response = client.post(
        f"/vista/{mine}/bills",
        data={"name": "x", "due_day": "1", "account_id": str(account_id), "amount": "1"},
    )

    assert response.status_code == 404
    assert client.get(f"/vista/{mine}/accounts/{account_id}/qr").status_code == 404


def test_a_bill_added_after_its_due_day_starts_next_month(client: TestClient) -> None:
    vista_id = make_vista()
    add_bill(client, vista_id, add_account(client, vista_id), day=3)

    page = client.get(f"/vista/{vista_id}/bills").text

    assert "Oct 3" in page
    assert sum(owed(vista_id, date(2026, 10, 1)).values()) == 1_800_000
