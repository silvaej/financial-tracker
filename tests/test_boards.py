"""One Cash Flow board per payout, with a payout on every expense (#271)."""

import re
from collections.abc import Generator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.main import app
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id, payout_id
from tests.conftest import oauth_login as _oauth_login


@pytest.fixture
def real_client() -> Generator[TestClient, None, None]:
    original = app.dependency_overrides.pop(get_current_user, None)
    yield TestClient(app)
    if original is not None:
        app.dependency_overrides[get_current_user] = original


def _channel(db: Session, name: str = "BPI", current_amount: float = 0) -> models.Channel:
    channel = crud.create_channel(db, schemas.ChannelCreate(name=name), TEST_USER_ID)
    channel.current_amount = current_amount
    db.commit()
    return channel


def _template(db: Session, day: int, income: float, channel_id: int) -> models.PayoutTemplate:
    """A template with no board yet, so each test picks its own dates."""
    template = models.PayoutTemplate(
        user_id=TEST_USER_ID,
        payout_day=day,
        income_amount=income,
        receiving_channel_id=channel_id,
    )
    db.add(template)
    db.commit()
    return template


def _board(db: Session, template: models.PayoutTemplate, on_date: date) -> models.Payout:
    board = models.Payout(
        user_id=TEST_USER_ID,
        payout_template_id=template.id,
        date=on_date,
        income_amount=template.income_amount,
        receiving_channel_id=template.receiving_channel_id,
    )
    db.add(board)
    db.commit()
    return board


def _bill(db: Session, name: str, amount: float, channel_id: int, template_id: int | None) -> None:
    db.add(
        models.Expense(
            user_id=TEST_USER_ID,
            name=name,
            amount=amount,
            channel_id=channel_id,
            payout_template_id=template_id,
        )
    )
    db.commit()


def test_each_bill_is_deducted_once_a_month_and_balances_carry_across_boards() -> None:
    db = TestingSessionLocal()
    try:
        channel = _channel(db, current_amount=100)
        fifth = _template(db, 5, 0, channel.id)  # never gets a board
        mid = _template(db, 15, 1000, channel.id)
        end = _template(db, 30, 500, channel.id)
        boards = [
            _board(db, mid, date(2026, 1, 15)),
            _board(db, end, date(2026, 1, 30)),
            _board(db, mid, date(2026, 2, 15)),
            _board(db, end, date(2026, 2, 28)),
        ]
        _bill(db, "Food", 200, channel.id, mid.id)
        _bill(db, "Rent", 300, channel.id, end.id)
        # Both fall on each month's earliest board.
        _bill(db, "Legacy", 50, channel.id, None)
        _bill(db, "No board", 10, channel.id, fifth.id)

        ending = [crud.channel_balances(db, board.id, TEST_USER_ID)[0][1] for board in boards]
        # 100 + 1000 - 260 = 840; + 500 - 300 = 1040;
        # + 1000 - 260 = 1780; + 500 - 300 = 1980.
        assert ending == [840, 1040, 1780, 1980]

        ledger = crud._board_ledger(db, TEST_USER_ID)
        first, second = boards[:2]
        assert [e.name for e in ledger.expenses[second.id]] == ["Rent"]
        assert ledger.carry_in[second.id][channel.id] == 840
        assert {e.name for e in ledger.expenses[first.id]} == {"Food", "Legacy", "No board"}
    finally:
        db.close()


@pytest.mark.parametrize(
    ("spent_on", "board_date"),
    [
        (date(2026, 12, 3), date(2026, 11, 30)),
        (date(2026, 12, 30), date(2026, 12, 30)),
        (date(2026, 3, 1), date(2026, 2, 28)),
    ],
)
def test_one_time_expense_goes_on_the_latest_board_on_or_before_its_date(
    spent_on: date, board_date: date
) -> None:
    db = TestingSessionLocal()
    try:
        channel = _channel(db)
        end = _template(db, 30, 0, channel.id)
        expense = crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(
                name="Gift",
                amount=100,
                channel_id=channel.id,
                payout_template_id=end.id,
                date=spent_on,
            ),
            TEST_USER_ID,
        )
        assert expense.payout.date == board_date
        assert expense.date == spent_on
    finally:
        db.close()


def test_editing_date_or_payout_moves_a_one_time_expense() -> None:
    db = TestingSessionLocal()
    try:
        channel = _channel(db)
        mid = _template(db, 15, 0, channel.id)
        end = _template(db, 30, 0, channel.id)

        def data(name: str, on: date, template_id: int) -> schemas.OneTimeExpenseUpdate:
            return schemas.OneTimeExpenseUpdate(
                name=name,
                amount=100,
                channel_id=channel.id,
                payout_template_id=template_id,
                date=on,
            )

        created = crud.create_one_time_expense(
            db,
            schemas.OneTimeExpenseCreate(**data("Gift", date(2026, 6, 20), mid.id).model_dump()),
            TEST_USER_ID,
        )
        assert created.payout.date == date(2026, 6, 15)

        for on, template_id, expected in (
            (date(2026, 7, 20), mid.id, date(2026, 7, 15)),
            (date(2026, 7, 20), end.id, date(2026, 6, 30)),
        ):
            updated = crud.update_one_time_expense(
                db, created.id, data("Gift", on, template_id), TEST_USER_ID
            )
            assert updated is not None
            assert updated.payout.date == expected
    finally:
        db.close()


@pytest.mark.parametrize("url", ["/expenses", "/one-time-expenses"])
def test_payout_is_required(client: TestClient, url: str) -> None:
    response = client.post(
        url, data={"name": "x", "amount": "1", "channel_id": "1", "date": "2026-06-01"}
    )
    assert response.status_code == 422


def _two_boards(client: TestClient) -> tuple[str, str, str, str]:
    """(channel id, channel id, board id, board id) with two payouts."""
    ids = []
    for name in ("A", "B"):
        page = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
        ids.append(re.findall(r'hx-delete="/channels/(\d+)"', page.text)[-1])
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    for day in ("1", "2"):
        client.post("/payout-templates", data={"income_amount": "0", "payout_day": day})
    db = TestingSessionLocal()
    try:
        first, second = crud.list_payout_templates(db, TEST_USER_ID)
        return ids[0], ids[1], board_id(first.id), board_id(second.id)
    finally:
        db.close()


def test_two_boards_can_place_the_same_channel(client: TestClient) -> None:
    channel, _, first, second = _two_boards(client)
    for board, x in ((first, "10"), (second, "20")):
        response = client.post(
            f"/channels/{channel}/placement", data={"payout_id": board, "x": x, "y": "0"}
        )
        assert response.status_code == 200
    db = TestingSessionLocal()
    try:
        placed = {str(p.payout_id): float(p.x) for p in db.scalars(select(models.ChannelPlacement))}
        assert placed == {first: 10.0, second: 20.0}
    finally:
        db.close()


def test_another_users_board_and_payout_are_not_found(
    real_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = TestingSessionLocal()
    try:
        alice = crud.create_user(db, "alice@example.com").id
        bob = crud.create_user(db, "bob@example.com").id
    finally:
        db.close()
    alice_template = payout_id(alice)
    alice_board = board_id(alice_template)
    db = TestingSessionLocal()
    try:
        bob_channel = crud.create_channel(db, schemas.ChannelCreate(name="Bob"), bob).id
    finally:
        db.close()

    _oauth_login(real_client, monkeypatch, email="bob@example.com", provider_user_id="g-bob")
    empty: dict[str, list[object]] = {
        "channel_placements": [],
        "goal_placements": [],
        "transfers": [],
        "goal_contributions": [],
    }
    for action in ("save", "preview"):
        response = real_client.post(f"/cashflow/{alice_board}/{action}", json=empty)
        assert response.status_code == 404
    placement = {"payout_id": alice_board, "x": "0", "y": "0"}
    url = f"/channels/{bob_channel}/placement"
    assert real_client.post(url, data=placement).status_code == 404
    for url_base, data in (
        ("/expenses", {}),
        ("/one-time-expenses", {"date": "2026-06-01"}),
    ):
        response = real_client.post(
            url_base,
            data={
                "name": "x",
                "amount": "1",
                "channel_id": str(bob_channel),
                "payout_template_id": alice_template,
                **data,
            },
        )
        assert response.status_code == 404


def test_template_with_a_transfer_cannot_be_deleted(client: TestClient) -> None:
    a, b, first, _ = _two_boards(client)
    client.post(
        "/transfers",
        data={"payout_id": first, "from_channel_id": a, "to_channel_id": b, "amount": "5"},
    )
    db = TestingSessionLocal()
    try:
        template = crud.list_payout_templates(db, TEST_USER_ID)[0].id
    finally:
        db.close()
    assert client.delete(f"/payout-templates/{template}").status_code == 409


def test_placements_alone_do_not_block_deleting_a_template(client: TestClient) -> None:
    channel, _, first, _ = _two_boards(client)
    client.post(f"/channels/{channel}/placement", data={"payout_id": first, "x": "0", "y": "0"})
    db = TestingSessionLocal()
    try:
        template = crud.list_payout_templates(db, TEST_USER_ID)[0].id
    finally:
        db.close()
    assert client.delete(f"/payout-templates/{template}").status_code == 200
    db = TestingSessionLocal()
    try:
        assert db.scalars(select(models.ChannelPlacement)).all() == []
    finally:
        db.close()


def test_payout_notice_shows_on_both_pages_until_dismissed(client: TestClient) -> None:
    text = "Please check the payout assignments"
    assert text not in client.get("/expenses").text
    assert text not in client.get("/cashflow").text

    db = TestingSessionLocal()
    try:
        user = crud.get_user(db, TEST_USER_ID)
        assert user is not None
        user.needs_payout_review = True
        db.commit()
    finally:
        db.close()
    assert text in client.get("/expenses").text
    assert text in client.get("/cashflow").text

    assert text not in client.post("/expenses/notice/dismiss").text
    assert text not in client.get("/expenses").text
    assert text not in client.get("/cashflow").text


def test_calendar_does_not_save_boards_for_a_skipped_past_month(client: TestClient) -> None:
    payout_id()
    client.get("/calendar", params={"year": 2020, "month": 1})
    db = TestingSessionLocal()
    try:
        assert all(p.date.year != 2020 for p in crud.list_payouts(db, TEST_USER_ID))
    finally:
        db.close()


def _spend(db: Session, channel_id: int, template_id: int, on: date, amount: float) -> date:
    expense = crud.create_one_time_expense(
        db,
        schemas.OneTimeExpenseCreate(
            name="Spend",
            amount=amount,
            channel_id=channel_id,
            payout_template_id=template_id,
            date=on,
        ),
        TEST_USER_ID,
    )
    return expense.payout.date


def _month_end(db: Session, year: int, month: int) -> float:
    board = [
        p
        for p in crud.list_payouts(db, TEST_USER_ID)
        if (p.date.year, p.date.month) == (year, month)
    ][-1]
    return crud.channel_balances(db, board.id, TEST_USER_ID)[0][1]


def test_one_time_expense_creates_whole_months_and_none_before_history() -> None:
    db = TestingSessionLocal()
    try:
        channel = _channel(db)
        mid = _template(db, 15, 1000, channel.id)
        end = _template(db, 30, 500, channel.id)
        _bill(db, "Rent", 100, channel.id, end.id)

        # No boards yet: March is created, with both payouts.
        assert _spend(db, channel.id, mid.id, date(2026, 3, 20), 50) == date(2026, 3, 15)
        assert _month_end(db, 2026, 3) == 1350  # 1000 + 500 - 100 - 50

        # The "30th" before Jan 10 is in Dec 2025, before history starts.
        assert _spend(db, channel.id, end.id, date(2026, 1, 10), 20) == date(2026, 3, 15)
        assert _month_end(db, 2026, 3) == 1330
        assert len(crud.list_payouts(db, TEST_USER_ID)) == 2

        assert _spend(db, channel.id, mid.id, date(2026, 5, 16), 30) == date(2026, 5, 15)
        assert _month_end(db, 2026, 5) == 2700  # 1330 + 1000 + 500 - 100 - 30
    finally:
        db.close()


def test_deleting_a_template_keeps_its_months_in_the_balance_chain() -> None:
    db = TestingSessionLocal()
    try:
        channel = _channel(db)
        mid = _template(db, 15, 1000, channel.id)
        end = _template(db, 30, 500, channel.id)
        _bill(db, "Food", 100, channel.id, mid.id)
        _board(db, end, date(2020, 1, 30))
        _board(db, mid, date(2020, 2, 15))
        _board(db, end, date(2099, 1, 30))
        assert _month_end(db, 2020, 2) == 1300  # (500 - 100) + 1000 - 100
        assert _month_end(db, 2099, 1) == 1700

        crud.delete_payout_template(db, end.id, TEST_USER_ID)

        # Past month: no income, bill still deducted. Upcoming: the real board.
        assert _month_end(db, 2020, 1) == -100
        assert _month_end(db, 2020, 2) == 800
        assert _month_end(db, 2099, 1) == 1700  # 800 + 1000 - 100
    finally:
        db.close()
