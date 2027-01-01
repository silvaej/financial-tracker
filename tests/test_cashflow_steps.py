"""Cash Flow as ordered steps and a map (#328, #329), and the menu count (#330).

conftest's today is 2026-09-20."""

import re
from collections.abc import Callable
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal

FRAGMENT = {"HX-Request": "true"}


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _board() -> int:
    """This month's board."""
    with TestingSessionLocal() as db:
        boards = db.scalars(select(models.Payout).order_by(models.Payout.date))
        return next(p.id for p in boards if (p.date.year, p.date.month) == (2026, 9))


def _setup(client: TestClient, day: int = 25) -> int:
    """Payroll (1) receives 1,000 on `day`, sends 600 to Wallet (2), which
    sends 100 on to Savings (3). Rent is paid from Wallet."""
    for name in ("Payroll", "Wallet", "Savings"):
        data = {"name": name, "color": "#123456"}
        client.post("/channels", data=data)
    client.post(
        "/payout-templates",
        data={"payout_day": str(day), "income_amount": "1000", "receiving_channel_id": "1"},
    )
    client.post(
        "/expenses",
        data={"name": "Rent", "amount": "500", "channel_id": "2", "payout_template_id": "1"},
    )
    client.get("/cashflow")
    board = _board()
    # Added out of order: the second step is entered first.
    for source, target, amount in (("2", "3", "100"), ("1", "2", "600")):
        client.post(
            "/transfers",
            data={
                "payout_id": str(board),
                "from_channel_id": source,
                "to_channel_id": target,
                "amount": amount,
            },
        )
    return board


def _page(client: TestClient) -> str:
    return client.get("/cashflow", headers=FRAGMENT).text


def _selected(client: TestClient) -> str:
    """The steps of the payout the page opens on."""
    page = _page(client)
    panel = page.split(f'data-payout-id="{_board()}"')[1]
    return panel.split('data-segment-panel="map"')[0]


def _sent() -> list[bool]:
    with TestingSessionLocal() as db:
        return [t.sent for t in db.scalars(select(models.Transfer).order_by(models.Transfer.id))]


def test_steps_are_ordered_so_money_arrives_first(client: TestClient) -> None:
    _setup(client)

    page = _selected(client)

    assert page.index("From Payroll") < page.index("From Wallet")
    assert "After step 1" in page
    assert "Covers Rent (₱500.00)" in page
    # The bill makes the first transfer due by payday; the other can wait.
    assert 'cf-chip-gold">By Sep 25<' in page and 'cf-chip-gray">By Sep 25<' in page
    assert "Before " not in page
    assert "Next payout · in 5 days" in page
    assert "0 of 2 transfers sent · 1 bill to pay" in page


def test_ticking_a_transfer_updates_progress_and_the_menu_count(client: TestClient) -> None:
    _setup(client)
    assert client.get("/cashflow/pending").text.startswith("2<span")

    response = client.patch("/transfers/2/sent", data={"sent": "true"})

    assert response.headers["HX-Trigger"] == "pendingChanged"
    assert "1 of 2 transfers sent" in response.text
    assert client.get("/cashflow/pending").text.startswith("1<span")
    client.patch("/transfers/2/sent", data={"sent": "false"})
    assert _sent() == [False, False]


def test_mark_all_sent_takes_one_step_and_the_count_hides_at_zero(client: TestClient) -> None:
    board = _setup(client)

    client.post(f"/cashflow/{board}/steps/1/sent")
    assert _sent() == [False, True]
    page = client.post(f"/cashflow/{board}/steps/2/sent").text

    assert "All transfers are sent. 1 bill left to pay." in page
    assert client.get("/cashflow/pending").text.startswith("<span")


@pytest.mark.parametrize(
    ("day", "eyebrow", "chip"),
    [(20, "Today is payday", "Due today"), (18, "Payday was 2 days ago", "Late · due Sep 18")],
)
def test_payday_and_overdue_states(
    client: TestClient, freeze_today: Callable[[date], None], day: int, eyebrow: str, chip: str
) -> None:
    # Set up before the pay day, then look at it afterwards.
    freeze_today(date(2026, 9, 1))
    _setup(client, day)
    freeze_today(date(2026, 9, 20))

    page = _page(client)

    assert eyebrow in page
    assert chip in page


def test_bills_are_ticked_off_for_the_boards_month(client: TestClient) -> None:
    board = _setup(client)

    page = client.post(f"/cashflow/{board}/bills/1/paid", data={"paid": "true"}).text
    assert "bills paid" in page
    with TestingSessionLocal() as db:
        expense = db.get(models.Expense, 1)
        assert expense is not None and (expense.paid_year, expense.paid_month) == (2026, 9)

    client.post(f"/cashflow/{board}/bills/1/paid", data={"paid": "false"})
    with TestingSessionLocal() as db:
        assert db.scalars(select(models.ExpensePayment)).all() == []


def test_top_up_covers_short_accounts_and_can_be_undone(client: TestClient) -> None:
    board = _setup(client)
    client.patch("/transfers/2", data={"amount": "300"})
    assert "Add ₱300.00 from Payroll" in _page(client)

    page = client.post(f"/cashflow/{board}/top-up").text

    assert "1 top-up added from Payroll" in page
    assert "Top-up so Wallet does not end short" in page
    assert "will still be short" not in page
    assert "Payroll will be short" not in page
    client.patch("/transfers/2", data={"amount": "2000"})
    assert "Payroll will be short" in _page(client)
    client.delete(f"/cashflow/{board}/top-up")
    assert len(_sent()) == 2


def test_a_channels_balance_and_the_leftover_carry_over(client: TestClient) -> None:
    _setup(client)
    client.patch("/assets/channels/2", data={"current_amount": "50"})

    with TestingSessionLocal() as db:
        data = crud.cashflow_page_data(db, TEST_USER_ID, 2026, 10)
    nets = {r["channel"].name: r["net"] for r in data["payout_data"][0]["balance_rows"]}

    # September ends with 50 + 600 - 100 - 500 = 50; October's rent takes it short.
    assert nets["Wallet"] == -450


def test_map_lays_accounts_out_from_the_receiving_one(client: TestClient) -> None:
    _setup(client)
    client.post("/channels", data={"name": "Idle", "color": "#123456"})

    with TestingSessionLocal() as db:
        data = crud.cashflow_page_data(db, TEST_USER_ID)
    board_map = data["payout_data"][0]["map"]

    assert [(n["channel"].name, n["column"]) for n in board_map["nodes"]] == [
        ("Payroll", 0),
        ("Wallet", 1),
        ("Savings", 2),
    ]
    assert [i["channel"].name for i in board_map["idle"]] == ["Idle"]


def test_map_idle_account_sends_from_itself(client: TestClient) -> None:
    board = _setup(client)
    client.post("/channels", data={"name": "Idle", "color": "#123456"})

    page = _page(client)
    assert 'aria-label="Add transfer from Idle"' in page
    pop = page.split(f'id="idle-{board}-4"')[1].split("</form>")[0]
    assert "Send from Idle" in pop
    assert 'name="from_channel_id" value="4"' in pop
    assert "Choose where" in pop
    assert 'value="channel-1"' in pop
    assert 'value="channel-4"' not in pop


def test_map_order_is_saved_copied_forward_and_reset(client: TestClient) -> None:
    board = _setup(client)
    client.post(
        "/transfers",
        data={
            "payout_id": str(board),
            "from_channel_id": "1",
            "to_channel_id": "3",
            "amount": "900",
        },
    )

    def siblings(month: int) -> list[str]:
        with TestingSessionLocal() as db:
            data = crud.cashflow_page_data(db, TEST_USER_ID, 2026, month)
        nodes = data["payout_data"][0]["map"]["nodes"]
        return [n["channel"].name for n in nodes if n["parent"] == 1]

    # A bill depends on Wallet, so it comes first until the user says otherwise.
    assert siblings(9) == ["Wallet", "Savings"]
    client.post(f"/cashflow/{board}/order", data={"channel_ids": "3,2"})
    assert siblings(9) == ["Savings", "Wallet"]
    with TestingSessionLocal() as db:
        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 10)
        db.commit()
        orders = db.scalars(select(models.ChannelPlacement.sort_order)).all()
    assert sorted(o for o in orders if o is not None) == [0, 0, 1, 1]
    client.delete(f"/cashflow/{board}/order")
    assert siblings(9) == ["Wallet", "Savings"]


@pytest.mark.parametrize(
    ("method", "url", "data"),
    [
        ("patch", "/transfers/1/sent", {"sent": "true"}),
        ("post", "/cashflow/1/steps/1/sent", None),
        ("post", "/cashflow/1/top-up", None),
        ("delete", "/cashflow/1/top-up", None),
        ("post", "/cashflow/1/bills/1/paid", {"paid": "true"}),
        ("post", "/cashflow/1/order", {"channel_ids": "1"}),
        ("delete", "/cashflow/1/order", None),
    ],
)
def test_another_users_board_is_not_found(
    client: TestClient, method: str, url: str, data: dict[str, str] | None
) -> None:
    with TestingSessionLocal() as db:
        other = crud.create_user(db, "other@example.com")
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Theirs"), other.id)
        template = crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(payout_day=25, receiving_channel_id=channel.id),
            other.id,
        )
        crud.ensure_payouts_for_month(db, other.id, 2026, 9)
        board = db.scalars(select(models.Payout).order_by(models.Payout.id)).first()
        assert board is not None
        db.add(
            models.Transfer(
                payout_id=board.id,
                from_channel_id=channel.id,
                to_channel_id=channel.id,
                amount=1,
                user_id=other.id,
            )
        )
        crud.create_expense(
            db,
            schemas.ExpenseCreate(
                name="Theirs",
                amount=1,
                channel_id=channel.id,
                payout_template_id=template.id,
            ),
            other.id,
        )
        db.commit()

    response = client.request(method, url, data=data)

    assert response.status_code == 404


def test_past_due_line_leaves_out_a_zero_count(
    client: TestClient, freeze_today: Callable[[date], None]
) -> None:
    freeze_today(date(2026, 9, 1))
    board = _setup(client, day=18)
    freeze_today(date(2026, 9, 20))

    page = client.post(f"/cashflow/{board}/steps/1/sent").text

    assert "1 bill past due" in page
    assert "0 transfers" not in page
    assert "Pay the bills below." in page


def test_accounts_at_one_depth_follow_the_order_they_are_funded() -> None:
    names = {1: "Payroll", 2: "Zeta", 3: "Alpha", 4: "End"}
    channels = {i: models.Channel(id=i, name=name) for i, name in names.items()}
    moves = [
        {"from_id": a, "to_id": b, "goal": None, "urgent": False, "sent": False, "amount": 1}
        for a, b in ((3, 4), (2, 4), (1, 2), (1, 3))
    ]

    steps = crud._steps(moves, channels)

    assert [step["channel"].name for step in steps] == ["Payroll", "Zeta", "Alpha"]


def test_a_transfer_names_the_goal_the_money_moves_on_to(client: TestClient) -> None:
    board = _setup(client)
    client.post("/goals", data={"name": "Trip", "target": "1000", "months": "5"})
    client.post(
        "/goal-contributions",
        data={"goal_id": "1", "channel_id": "3", "payout_id": str(board), "amount": "50"},
    )

    assert "Then moves on to Trip" in _selected(client)


def test_add_forms_start_on_the_next_payout_and_its_account() -> None:
    channels = [models.Channel(id=1, name="Alpha"), models.Channel(id=2, name="Payroll")]
    templates = [
        models.PayoutTemplate(id=1, payout_day=5, receiving_channel_id=1),
        models.PayoutTemplate(id=2, payout_day=25, receiving_channel_id=2),
    ]

    defaults = crud.add_form_defaults(channels, templates, date(2026, 9, 20))

    assert defaults == {"default_payout_id": 2, "default_channel_id": 2}
    assert crud.add_form_defaults(channels, [], date(2026, 9, 20))["default_channel_id"] == 1


def test_cash_flow_qr_buttons_carry_the_amount_to_pay(client: TestClient) -> None:
    _setup(client)
    with TestingSessionLocal() as db:
        for channel in db.scalars(select(models.Channel)):
            channel.qr_data, channel.qr_mimetype = b"png", "image/png"
        db.commit()

    page = _selected(client)

    # The two transfers, into Wallet and Savings.
    assert 'data-qr-amount="₱600.00"' in page
    assert 'data-qr-amount="₱100.00"' in page
    # Expenses keeps the plain viewer.
    assert "data-qr-amount" not in client.get("/expenses", headers=FRAGMENT).text
