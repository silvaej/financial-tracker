import re
from datetime import UTC, date, datetime

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal


def _create_channel(client: TestClient, name: str) -> str:
    response = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(rf'value="{re.escape(name)}">.*?/channels/(\d+)"', response.text, re.DOTALL)
    assert match is not None
    return match.group(1)


def _create_payout_template(
    client: TestClient, payout_day: int, income: str, channel_id: str
) -> str:
    response = client.post(
        "/payout-templates",
        data={
            "income_amount": income,
            "receiving_channel_id": channel_id,
            "payout_day": str(payout_day),
        },
    )
    # Periods are listed in ascending payout_day, so the just-created one
    # (highest payout_day among these fixtures) is the last match once more
    # than one exists.
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def _cash_flow_month_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-cash-flow-month-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_cashflow_page_renders(client: TestClient) -> None:
    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Cash Flow" in response.text
    assert 'id="cashflow-page"' in response.text


def test_expenses_page_no_longer_shows_cash_flow(client: TestClient) -> None:
    response = client.get("/expenses")
    assert response.status_code == 200
    assert 'id="cashflow-page"' not in response.text
    assert "Generate transfers" not in response.text


def test_two_payout_templates_sharing_a_month_combine_into_one_section(
    client: TestClient,
) -> None:
    """#240 phase 5a: two payout templates whose Payouts land in the same
    calendar month no longer get two separate Cash Flow sections -- their
    income combines into one shared balance. Both templates' real-dated
    Payouts are forced onto the same explicit month directly (rather than
    relying on today's real date putting two different payout_day values in
    the same month, which isn't reliable near a month boundary) so this is
    deterministic regardless of what day the suite runs on."""
    a = _create_channel(client, "Channel A")
    client.patch("/payout-templates/count", data={"payouts_per_month": "2"})
    cycle_1 = _create_payout_template(client, 15, "1000", a)
    cycle_2 = _create_payout_template(client, 16, "500", a)

    db = TestingSessionLocal()
    try:
        payout_1 = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == int(cycle_1))
        )
        payout_2 = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == int(cycle_2))
        )
        assert payout_1 is not None and payout_2 is not None
        payout_1.date = date(2026, 6, 15)
        payout_2.date = date(2026, 6, 16)
        shared_month = db.scalar(
            select(models.CashFlowMonth).where(
                models.CashFlowMonth.user_id == TEST_USER_ID,
                models.CashFlowMonth.year == 2026,
                models.CashFlowMonth.month == 6,
            )
        )
        if shared_month is None:
            shared_month = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=6)
            db.add(shared_month)
            db.flush()
        shared_month_id = shared_month.id  # captured before commit expires the instance
        # Collapse down to exactly that one CashFlowMonth -- whichever
        # other one(s) create_payout_template made for today's real date
        # would otherwise also exist and (being more recent) win the "most
        # recent month" pick cashflow_page_data makes.
        db.query(models.CashFlowMonth).filter(
            models.CashFlowMonth.user_id == TEST_USER_ID,
            models.CashFlowMonth.id != shared_month_id,
        ).delete()
        db.commit()
    finally:
        db.close()

    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": str(shared_month_id), "x": "0", "y": "0"},
    )

    # Explicit (year, month) -- #240 phase 5b defaults /cashflow to today's
    # real month now that real navigation exists, not "whichever month
    # happens to be the only one left", so June 2026 (what this test forced
    # everything onto above) needs asking for by name.
    response = client.get("/cashflow", params={"year": 2026, "month": 6})
    assert response.status_code == 200
    # Exactly one combined section, not two.
    assert response.text.count('class="section-title">June 2026 cash flow') == 1
    # Combined income: 1000 + 500 = 1500, not two separate 1000/500 sections.
    assert "1,500.00" in response.text


def test_new_channel_starts_in_toolbox_not_on_canvas(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert 'class="toolbox-item"' in response.text
    assert f'data-node-id="channel-{a}"' in response.text
    assert f'data-position-url="/channels/{a}/placement"' not in response.text


def test_placing_channel_moves_it_from_toolbox_to_canvas(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)

    response = client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "50", "y": "60"},
    )
    assert response.status_code == 200
    assert f'data-position-url="/channels/{a}/placement"' in response.text
    assert 'data-x="50.0"' in response.text
    assert 'data-y="60.0"' in response.text


def _png_bytes() -> bytes:
    # Valid 1x1 transparent PNG.
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360606060000000050001a5f6454000000000"
        "49454e44ae426082"
    )


def test_qr_button_renders_on_toolbox_item_and_canvas_node(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)

    no_qr = client.get("/cashflow")
    assert f'data-qr-url="/channels/{a}/qr"' not in no_qr.text

    client.patch(
        f"/channels/{a}",
        data={"name": "Channel A", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )

    toolbox = client.get("/cashflow")
    assert f'data-qr-url="/channels/{a}/qr"' in toolbox.text

    cash_flow_month_id = _cash_flow_month_id(client)
    placed = client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "10", "y": "20"},
    )
    assert f'data-qr-url="/channels/{a}/qr"' in placed.text


def test_unfunded_channel_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "0", a)

    client.post(
        "/expenses",
        data={"name": "B bill", "amount": "500", "channel_id": b},
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Channel B is short this payout" in response.text


def test_underfunded_goal_shows_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Emergency Fund isn't fully funded this payout" in response.text


def test_fully_funded_goal_has_no_warning(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    cycle_id = _create_payout_template(client, 15, "1000", a)
    goal = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    client.post(
        "/goal-contributions",
        data={
            "goal_id": goal_id,
            "channel_id": a,
            "cycle_id": cycle_id,
            "amount": "1000",
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "isn't fully funded" not in response.text


# --- Onboarding nudge (#138) --------------------------------------------------


def test_shows_nudge_when_no_transfers_yet(client: TestClient) -> None:
    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "nudge-banner" in response.text
    assert "Route your money onward" in response.text


def test_nudge_disappears_once_a_transfer_exists(client: TestClient) -> None:
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)

    response = client.post(
        "/transfers",
        data={
            "cash_flow_month_id": cash_flow_month_id,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "100",
        },
    )
    assert "nudge-banner" not in response.text


def test_dismissing_nudge_clears_it_even_while_still_empty(client: TestClient) -> None:
    response = client.post("/cashflow/nudge/dismiss")
    assert response.status_code == 200
    assert "nudge-banner" not in response.text

    response = client.get("/cashflow")
    assert "nudge-banner" not in response.text


def test_one_time_expense_shows_in_channel_expense_breakdown(client: TestClient) -> None:
    """A one-time expense tagged to a channel folds into that channel's
    "Expenses" node breakdown the same way a recurring one does, so the
    canvas stays consistent with the balance it's subtracted from -- see
    crud.cashflow_page_data's comment on all_one_time_expenses.

    Dated today (payout_day=today.day guarantees this template's Payout also
    lands today, i.e. the same CashFlowMonth) -- Cash Flow defaults to
    showing today's real month, so a one-time expense dated outside it
    wouldn't appear here at all (that's covered elsewhere)."""
    today = datetime.now(UTC).date()
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, today.day, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "0", "y": "0"},
    )
    client.post(
        "/one-time-expenses",
        data={
            "name": "Aircon Repair",
            "amount": "350",
            "channel_id": a,
            "date": today.isoformat(),
        },
    )

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert "Aircon Repair" in response.text
    assert "350.00" in response.text
    # The channel's own balance (income - the one-time expense) reflects it too.
    assert "650.00" in response.text


# --- Month navigation + lazy generation (#240 phase 5b) ----------------------


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year, month + 1) if month < 12 else (year + 1, 1)


def test_month_nav_shows_this_month_pill_when_viewing_the_current_month(
    client: TestClient,
) -> None:
    response = client.get("/cashflow")
    assert response.status_code == 200
    assert ">This month<" in response.text
    assert "Jump to today" not in response.text


def test_month_nav_shows_jump_to_today_when_viewing_another_month(client: TestClient) -> None:
    today = datetime.now(UTC).date()
    year, month = _next_month(today.year, today.month)

    response = client.get("/cashflow", params={"year": year, "month": month})
    assert response.status_code == 200
    assert "Jump to today" in response.text
    assert ">This month<" not in response.text


def test_month_nav_prev_next_point_to_adjacent_months(client: TestClient) -> None:
    response = client.get("/cashflow", params={"year": 2026, "month": 6})
    assert response.status_code == 200
    assert "year=2026&amp;month=5" in response.text
    assert "year=2026&amp;month=7" in response.text
    assert "June 2026" in response.text


def test_navigating_to_a_new_future_month_generates_it_with_copied_placements_but_no_transfers(
    client: TestClient,
) -> None:
    """#240 phase 5b: visiting a month that's never been seen before lazily
    generates it (crud.ensure_cash_flow_month) -- a fresh Payout for every
    PayoutTemplate so its income is real rather than zero, and channel/goal
    canvas *positions* copied forward from the most recent prior month, but
    never Transfer/GoalContribution amounts -- those always start empty and
    explicit for a brand-new month, same as every other user-entered amount
    in this app."""
    today = datetime.now(UTC).date()
    a = _create_channel(client, "Channel A")
    b = _create_channel(client, "Channel B")
    _create_payout_template(client, today.day, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "42", "y": "99"},
    )
    client.post(
        f"/channels/{b}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "10", "y": "10"},
    )
    client.post(
        "/transfers",
        data={
            "cash_flow_month_id": cash_flow_month_id,
            "from_channel_id": a,
            "to_channel_id": b,
            "amount": "100",
        },
    )

    next_year, next_month = _next_month(today.year, today.month)
    response = client.get("/cashflow", params={"year": next_year, "month": next_month})
    assert response.status_code == 200
    # Both channels show up already placed, at the exact positions copied
    # forward from this month...
    assert f'data-node-id="channel-{a}"' in response.text
    assert f'data-node-id="channel-{b}"' in response.text
    assert 'data-x="42.0"' in response.text
    assert 'data-y="10.0"' in response.text
    # ...with real income from this new month's own freshly-generated
    # Payout added on top of the 900 (1000 income - 100 transferred out)
    # carried in from this month -- 1000 alone (no new income) would leave
    # it at 900, not 1900.
    assert "1,900.00" in response.text
    # ...but last month's transfer is NOT carried forward -- amounts stay
    # explicit/user-entered per month, only positions copy forward.
    assert 'data-edge-id="transfer-' not in response.text


def test_navigating_back_to_an_existing_month_shows_its_real_unchanged_data(
    client: TestClient,
) -> None:
    """Browsing to a month that already has real, saved data shows it
    exactly as-is -- no ClosedCycle-style snapshot needed, since balances
    are always computed live from real history (see crud._all_channel_balances)."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)

    db = TestingSessionLocal()
    try:
        payout = db.scalar(select(models.Payout))
        assert payout is not None
        payout.date = date(2026, 3, 15)
        cash_flow_month = db.scalar(select(models.CashFlowMonth))
        assert cash_flow_month is not None
        cash_flow_month.year, cash_flow_month.month = 2026, 3
        cash_flow_month_id = cash_flow_month.id
        db.commit()
    finally:
        db.close()

    # The balance figure only renders for a channel actually placed on the
    # canvas (toolbox entries don't show it) -- see test_channel_current_amount.
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": str(cash_flow_month_id), "x": "0", "y": "0"},
    )

    first = client.get("/cashflow", params={"year": 2026, "month": 3})
    assert first.status_code == 200
    assert "March 2026 cash flow" in first.text
    assert "1,000.00" in first.text

    # Visiting again returns the exact same already-existing data, not a
    # freshly (re)generated empty month.
    again = client.get("/cashflow", params={"year": 2026, "month": 3})
    assert again.status_code == 200
    assert "March 2026 cash flow" in again.text
    assert "1,000.00" in again.text


def test_one_time_expense_form_has_no_payout_dropdown(client: TestClient) -> None:
    """#240 phase 5b drops the vestigial, ownership-only payout/cycle
    selection from the OneTimeExpense add/edit form entirely -- its month
    is derived purely from the date field now (see
    crud.create_one_time_expense)."""
    channel_id = _create_channel(client, "BPI")
    _create_payout_template(client, 15, "1000", channel_id)
    client.post(
        "/one-time-expenses",
        data={
            "name": "Aircon Repair",
            "amount": "350",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )

    response = client.get("/expenses", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert 'name="cycle_id"' not in response.text
    assert ">Payout<" not in response.text


# --- Lazy generation internals (crud.ensure_payouts_for_month /
# crud.ensure_cash_flow_month, #240 phase 5b) -------------------------------


def test_ensure_payouts_for_month_clamps_day_into_shorter_months() -> None:
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        template = models.PayoutTemplate(
            user_id=TEST_USER_ID,
            income_amount=1000,
            receiving_channel_id=channel.id,
            payout_day=31,
        )
        db.add(template)
        db.commit()

        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 4)  # April has 30 days
        payout = db.scalar(
            select(models.Payout).where(models.Payout.payout_template_id == template.id)
        )
        assert payout is not None
        assert payout.date == date(2026, 4, 30)

        # Idempotent -- calling again for the same month doesn't create a
        # second Payout for the same template.
        crud.ensure_payouts_for_month(db, TEST_USER_ID, 2026, 4)
        count = db.scalar(
            select(func.count())
            .select_from(models.Payout)
            .where(models.Payout.payout_template_id == template.id)
        )
        assert count == 1
    finally:
        db.close()


def test_ensure_cash_flow_month_copies_from_most_recent_month_that_has_placements() -> None:
    """If the chronologically most recent prior CashFlowMonth has no
    placements at all (e.g. a month that only ever got a one-time expense,
    never touched on the canvas), ensure_cash_flow_month keeps looking
    further back for one that actually does, rather than treating "the
    single most recent month has none" as "nothing anywhere to copy"."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)

        month1 = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=1)
        db.add(month1)
        db.flush()
        db.add(
            models.ChannelPlacement(
                user_id=TEST_USER_ID,
                cash_flow_month_id=month1.id,
                channel_id=channel.id,
                x=11,
                y=22,
            )
        )
        month2 = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=2)
        db.add(month2)
        db.commit()

        month3 = crud.ensure_cash_flow_month(db, TEST_USER_ID, 2026, 3)
        placements = crud._channel_placements_for_month(db, month3.id, TEST_USER_ID)
        assert len(placements) == 1
        assert placements[0].channel_id == channel.id
        assert (float(placements[0].x), float(placements[0].y)) == (11.0, 22.0)
    finally:
        db.close()


# --- Auto-attached Goals (#209) -----------------------------------------------


def test_goal_with_channel_auto_attaches_like_expenses(client: TestClient) -> None:
    """A Goal whose channel_id is set gets the same auto-attached, no-
    manual-placement treatment as an Expense node: it renders directly under
    its channel with data-auto-attached="true", never creates a
    GoalPlacement row, and never shows up in the toolbox."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "0", "y": "0"},
    )
    goal = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    response = client.get("/cashflow")
    assert response.status_code == 200
    # Rendered exactly once, as the auto-attached canvas node -- not also as
    # a toolbox pill.
    assert response.text.count(f'data-node-id="goal-{goal_id}"') == 1
    assert 'data-auto-attached="true"' in response.text
    assert f'data-channel-id="{a}"' in response.text
    # A manually-placed goal node carries a placement endpoint and a remove
    # button -- the auto-attached one has neither.
    assert f'data-position-url="/goals/{goal_id}/placement"' not in response.text
    toolbox_match = re.search(
        r'<div class="toolbox">(.*?)<div class="canvas"', response.text, re.DOTALL
    )
    assert toolbox_match is not None
    assert f"goal-{goal_id}" not in toolbox_match.group(1)

    db = TestingSessionLocal()
    try:
        placements = db.scalars(
            select(models.GoalPlacement).where(models.GoalPlacement.goal_id == int(goal_id))
        ).all()
        assert list(placements) == []
    finally:
        db.close()


def test_goal_without_channel_keeps_manual_toolbox_flow(client: TestClient) -> None:
    """A Goal with no channel_id is unaffected by #209 -- it still starts in
    the toolbox and only lands on the canvas (with a GoalPlacement row) once
    dragged/placed, exactly like before this feature existed."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    goal = client.post(
        "/goals",
        data={"name": "Vacation Fund", "target": "1000", "months": "1"},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert f'data-node-id="goal-{goal_id}"' in response.text
    assert 'data-auto-attached="true"' not in response.text
    assert f'data-position-url="/goals/{goal_id}/placement"' not in response.text

    cash_flow_month_id = _cash_flow_month_id(client)
    placed = client.post(
        f"/goals/{goal_id}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "20", "y": "30"},
    )
    assert placed.status_code == 200
    assert f'data-position-url="/goals/{goal_id}/placement"' in placed.text
    assert 'data-x="20.0"' in placed.text

    db = TestingSessionLocal()
    try:
        placement = db.scalar(
            select(models.GoalPlacement).where(models.GoalPlacement.goal_id == int(goal_id))
        )
        assert placement is not None
    finally:
        db.close()


def test_contribution_to_auto_attached_goal_updates_progress_and_warning(
    client: TestClient,
) -> None:
    """A contribution made through the canvas save payload (same shape the
    client sends today) to an auto-attached goal still updates its
    progress/contributed total and feeds the underfunded-goal warning --
    both of those are driven by real GoalContribution rows, independent of
    placement (see crud._cashflow_warnings_from_balances)."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "0", "y": "0"},
    )
    goal = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = int(match.group(1))

    before = client.get("/cashflow")
    assert "Emergency Fund isn't fully funded this payout" in before.text

    # The client never sends a goal_placements entry for an auto-attached
    # goal (see buildCanvasPayload) -- only the channel placement and the
    # goal-contribution edge are part of the payload.
    saved = client.post(
        f"/cashflow/{cash_flow_month_id}/save",
        json={
            "channel_placements": [{"channel_id": int(a), "x": 0, "y": 0}],
            "goal_placements": [],
            "transfers": [],
            "goal_contributions": [{"channel_id": int(a), "goal_id": goal_id, "amount": 1000}],
        },
    )
    assert saved.status_code == 200
    assert "Emergency Fund isn't fully funded this payout" not in saved.text
    assert "1,000.00 / " in saved.text

    db = TestingSessionLocal()
    try:
        assert (
            db.scalar(select(models.GoalPlacement).where(models.GoalPlacement.goal_id == goal_id))
            is None
        )
        contribution = db.scalar(
            select(models.GoalContribution).where(models.GoalContribution.goal_id == goal_id)
        )
        assert contribution is not None
        assert float(contribution.amount) == 1000.0
    finally:
        db.close()


def test_two_auto_attached_goals_under_same_channel_both_render(client: TestClient) -> None:
    """Two channel-linked goals sharing one channel both render as separate
    auto-attached nodes (client-side JS is responsible for stacking them
    without overlap -- this only checks the server renders both)."""
    a = _create_channel(client, "Channel A")
    _create_payout_template(client, 15, "1000", a)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{a}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "0", "y": "0"},
    )
    goal_1 = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "1000", "months": "1", "channel_id": a},
    )
    goal_2 = client.post(
        "/goals",
        data={"name": "New Laptop", "target": "500", "months": "1", "channel_id": a},
    )
    id_1 = re.search(r'/goals/(\d+)"', goal_1.text)
    id_2_matches = re.findall(r'/goals/(\d+)"', goal_2.text)
    assert id_1 is not None
    assert id_2_matches
    goal_id_1 = id_1.group(1)
    goal_id_2 = id_2_matches[-1]

    response = client.get("/cashflow")
    assert response.status_code == 200
    assert response.text.count(f'data-node-id="goal-{goal_id_1}"') == 1
    assert response.text.count(f'data-node-id="goal-{goal_id_2}"') == 1
    assert response.text.count('data-auto-attached="true"') == 2


def test_ensure_cash_flow_month_leaves_the_very_first_month_ever_empty() -> None:
    db = TestingSessionLocal()
    try:
        crud.create_channel(db, schemas.ChannelCreate(name="Channel A"), TEST_USER_ID)
        cash_flow_month = crud.ensure_cash_flow_month(db, TEST_USER_ID, 2026, 1)
        placements = crud._channel_placements_for_month(db, cash_flow_month.id, TEST_USER_ID)
        assert placements == []
    finally:
        db.close()


# --- Recurring expense deducted every month, not just once (#265) -----------


def test_recurring_expense_deducted_from_every_month_not_just_once() -> None:
    """Regression test for #265: crud._all_channel_balances used to subtract
    an active recurring Expense's amount from a channel's baseline carry
    exactly once, up front, before the per-CashFlowMonth loop -- meaning it
    only ever reduced the very first month's balance, and every later month
    carried that one-time deduction forward without ever being charged for
    the bill again. A recurring bill has to reduce the balance by its full
    amount in *every* month it's active, same as the UI already shows it as
    a node on every month's canvas. Two months of 1000 income with a 200/mo
    recurring expense should net 1600 by month 2's ending balance, not 1800
    (which is what the old once-only deduction produced: 1000 - 200 = 800
    carried into month 2, +1000 income, with no second 200 deducted)."""
    db = TestingSessionLocal()
    try:
        channel = crud.create_channel(db, schemas.ChannelCreate(name="BPI"), TEST_USER_ID)
        payout_template = models.PayoutTemplate(
            user_id=TEST_USER_ID,
            income_amount=1000,
            receiving_channel_id=channel.id,
            payout_day=15,
        )
        db.add(payout_template)
        db.flush()

        month_1 = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=1)
        month_2 = models.CashFlowMonth(user_id=TEST_USER_ID, year=2026, month=2)
        db.add_all([month_1, month_2])
        db.flush()
        month_2_id = month_2.id

        db.add_all(
            [
                models.Payout(
                    user_id=TEST_USER_ID,
                    payout_template_id=payout_template.id,
                    date=date(2026, 1, 15),
                    income_amount=1000,
                    receiving_channel_id=channel.id,
                ),
                models.Payout(
                    user_id=TEST_USER_ID,
                    payout_template_id=payout_template.id,
                    date=date(2026, 2, 15),
                    income_amount=1000,
                    receiving_channel_id=channel.id,
                ),
            ]
        )
        db.commit()

        crud.create_expense(
            db,
            schemas.ExpenseCreate(name="Netflix", amount=200, channel_id=channel.id),
            TEST_USER_ID,
        )

        _, balances_by_month = crud._all_channel_balances(db, TEST_USER_ID)
        month_2_balances = {c.id: net for c, net in balances_by_month[month_2_id]}
        assert month_2_balances[channel.id] == 1600
    finally:
        db.close()
