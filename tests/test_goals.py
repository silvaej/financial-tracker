import re

import pytest
from fastapi.testclient import TestClient

from app import crud, models
from tests.conftest import TEST_USER_ID, TestingSessionLocal, board_id

# Without the app shell, whose loading skeletons repeat page text.
FRAGMENT = {"HX-Request": "true"}


def _create_channel(client: TestClient, name: str) -> str:
    create = client.post("/channels", data={"name": name, "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', create.text)
    assert match is not None
    return match.group(1)


def _create_payout_template(client: TestClient, payout_day: int) -> str:
    create = client.post(
        "/payout-templates",
        data={"income_amount": "0", "payout_day": str(payout_day)},
    )
    match = re.search(r"/payout-templates/(\d+)", create.text)
    assert match is not None
    return match.group(1)


def _board_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-payout-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def _contribute(
    client: TestClient, goal_id: str, channel_id: str, cycle_id: str, amount: str
) -> None:
    response = client.post(
        "/goal-contributions",
        data={
            "goal_id": goal_id,
            "channel_id": channel_id,
            "payout_id": board_id(cycle_id),
            "amount": amount,
        },
    )
    assert response.status_code == 200


def test_create_goal_appears_on_page(client: TestClient) -> None:
    response = client.post("/goals", data={"name": "CAR DP", "target": "100000", "months": "6"})
    assert response.status_code == 200
    assert "CAR DP" in response.text


def test_update_goal_renames_and_changes_amounts(client: TestClient) -> None:
    create = client.post("/goals", data={"name": "Old Name", "target": "1000", "months": "1"})
    match = re.search(r'/goals/(\d+)"', create.text)
    assert match is not None
    goal_id = match.group(1)

    response = client.patch(
        f"/goals/{goal_id}",
        data={"name": "New Name", "target": "2000", "months": "4"},
    )
    assert response.status_code == 200
    assert "New Name" in response.text
    assert "Old Name" not in response.text


def test_create_goal_rejects_zero_or_negative_target(client: TestClient) -> None:
    for target in ("0", "-1000"):
        response = client.post("/goals", data={"name": "CAR DP", "target": target, "months": "6"})
        assert response.status_code == 422


def test_create_goal_rejects_zero_or_negative_months(client: TestClient) -> None:
    for months in ("0", "-1"):
        response = client.post(
            "/goals", data={"name": "CAR DP", "target": "100000", "months": months}
        )
        assert response.status_code == 422


def test_create_goal_rejects_whitespace_only_name(client: TestClient) -> None:
    response = client.post("/goals", data={"name": "   ", "target": "1000", "months": "1"})
    assert response.status_code == 422


def test_create_goal_with_starting_allocated(client: TestClient) -> None:
    """Regression test for #207: the add-goal row's "Allocated" input used to
    submit a value that GoalCreate silently dropped, always creating the
    goal with allocated=0 no matter what was typed."""
    response = client.post(
        "/goals",
        data={"name": "Emergency Fund", "target": "50000", "allocated": "15000", "months": "6"},
    )
    assert response.status_code == 200
    assert "Emergency Fund" in response.text
    assert "15,000.00" in response.text

    db = TestingSessionLocal()
    try:
        goal = crud.list_goals(db, TEST_USER_ID)[0]
        assert float(goal.allocated) == 15000.0
    finally:
        db.close()


def test_create_goal_rejects_negative_allocated(client: TestClient) -> None:
    response = client.post(
        "/goals",
        data={"name": "CAR DP", "target": "100000", "allocated": "-1", "months": "6"},
    )
    assert response.status_code == 422


def test_update_goal_rejects_zero_or_negative_target(client: TestClient) -> None:
    create = client.post("/goals", data={"name": "Old Name", "target": "1000", "months": "1"})
    match = re.search(r'/goals/(\d+)"', create.text)
    assert match is not None
    goal_id = match.group(1)

    response = client.patch(
        f"/goals/{goal_id}", data={"name": "Old Name", "target": "-2000", "months": "4"}
    )
    assert response.status_code == 422


def test_delete_goal(client: TestClient) -> None:
    create = client.post("/goals", data={"name": "Temp Goal", "target": "1000", "months": "1"})
    match = re.search(r'/goals/(\d+)"', create.text)
    assert match is not None
    goal_id = match.group(1)

    response = client.delete(f"/goals/{goal_id}")
    assert response.status_code == 200
    assert "Temp Goal" not in response.text


def test_goals_empty_state(client: TestClient) -> None:
    response = client.get("/goals")
    assert response.status_code == 200
    assert "No goals yet" in response.text


def test_goal_progress_percentage_reflects_allocated_over_target(client: TestClient) -> None:
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={
            "name": "Emergency Fund",
            "target": "1000",
            "months": "12",
            "channel_id": channel_id,
        },
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    _contribute(client, goal_id, channel_id, cycle_id, "250")

    response = client.get("/goals")
    assert "25%" in response.text


def test_goal_progress_caps_at_100_when_overallocated(client: TestClient) -> None:
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={"name": "Overfunded", "target": "1000", "months": "1", "channel_id": channel_id},
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    _contribute(client, goal_id, channel_id, cycle_id, "1500")

    response = client.get("/goals", headers=FRAGMENT)
    assert "100%" in response.text


def test_goal_progress_matches_spreadsheet_car_dp() -> None:
    goal = models.Goal(name="CAR DP", target=100000, allocated=0, months=6)
    progress = crud.goal_progress(goal)
    assert progress["monthly_needed"] == 100000 / 6
    assert progress["pct"] == 0.0
    assert progress["remaining"] == 100000


def test_goal_progress_matches_spreadsheet_emergency_fund() -> None:
    goal = models.Goal(
        name="1 month worth emergency fund", target=50000, allocated=9182.81, months=12
    )
    progress = crud.goal_progress(goal)
    assert round(progress["pct"], 2) == round(0.1836562 * 100, 2)
    assert round(progress["remaining"], 2) == 40817.19


def test_goal_payout_amount_splits_across_cycles() -> None:
    goal = models.Goal(name="Test", target=1000, allocated=0, months=1)
    assert crud.goal_payout_amount(goal, 2) == 500.0


def test_goal_payout_amount_without_round_up_stays_raw() -> None:
    goal = models.Goal(name="Test", target=950, allocated=0, months=1, round_up_to_hundred=False)
    assert crud.goal_payout_amount(goal, 2) == 475.0


def test_goal_payout_amount_rounds_up_to_nearest_hundred() -> None:
    goal = models.Goal(name="Test", target=950, allocated=0, months=1, round_up_to_hundred=True)
    assert crud.goal_payout_amount(goal, 2) == 500.0


def test_goal_payout_amount_with_zero_cycles_falls_back_to_monthly() -> None:
    goal = models.Goal(name="Test", target=1000, allocated=0, months=1)
    assert crud.goal_payout_amount(goal, 0) == 1000.0


def test_create_goal_with_channel_shows_badge(client: TestClient) -> None:
    channel = client.post("/channels", data={"name": "Savings", "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', channel.text)
    assert match is not None
    channel_id = match.group(1)

    response = client.post(
        "/goals",
        data={
            "name": "Trip Fund",
            "target": "1000",
            "months": "1",
            "channel_id": channel_id,
        },
    )
    assert response.status_code == 200
    assert "Trip Fund" in response.text
    assert "Savings" in response.text


def test_goal_round_up_toggle_reflected_on_page(client: TestClient) -> None:
    response = client.post(
        "/goals",
        data={
            "name": "Rounded Goal",
            "target": "950",
            "months": "1",
            "round_up_to_hundred": "on",
        },
    )
    assert response.status_code == 200
    assert _round_up_pressed(response.text) == "true"


def _round_up_pressed(html: str) -> str:
    match = re.search(r'aria-pressed="(true|false)"\s+hx-patch="/goals/\d+/round-up"', html)
    assert match is not None
    return match.group(1)


def _new_goal(client: TestClient) -> str:
    response = client.post("/goals", data={"name": "Trip", "target": "950", "months": "1"})
    match = re.search(r'/goals/(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_round_up_button_toggles_on_and_off(client: TestClient) -> None:
    goal_id = _new_goal(client)
    assert _round_up_pressed(client.get("/goals").text) == "false"

    on = client.patch(f"/goals/{goal_id}/round-up", data={"round_up_to_hundred": "true"})
    assert on.status_code == 200
    assert _round_up_pressed(on.text) == "true"
    assert "1,000.00/payout" in on.text

    off = client.patch(f"/goals/{goal_id}/round-up", data={"round_up_to_hundred": "false"})
    assert off.status_code == 200
    assert _round_up_pressed(off.text) == "false"
    assert "950.00/payout" in off.text


def test_editing_a_goal_keeps_round_up(client: TestClient) -> None:
    goal_id = _new_goal(client)
    client.patch(f"/goals/{goal_id}/round-up", data={"round_up_to_hundred": "true"})

    response = client.patch(
        f"/goals/{goal_id}",
        data={"name": "Renamed", "target": "950", "months": "1", "allocated": "0"},
    )

    assert response.status_code == 200
    assert "Renamed" in response.text
    assert _round_up_pressed(response.text) == "true"


def test_round_up_toggle_on_another_users_goal_is_404(client: TestClient) -> None:
    db = TestingSessionLocal()
    try:
        other = crud.create_user(db, "other@example.com")
        goal = models.Goal(name="Theirs", target=950, months=1, user_id=other.id)
        db.add(goal)
        db.commit()
        goal_id = goal.id
    finally:
        db.close()

    response = client.patch(f"/goals/{goal_id}/round-up", data={"round_up_to_hundred": "true"})

    assert response.status_code == 404
    db = TestingSessionLocal()
    try:
        theirs = db.get(models.Goal, goal_id)
        assert theirs is not None
        assert theirs.round_up_to_hundred is False
    finally:
        db.close()


def test_goal_progress_line_shows_percent_and_per_payout_only(client: TestClient) -> None:
    response = client.post("/goals", data={"name": "Trip", "target": "950", "months": "1"})
    assert re.search(r"0% · [^<]*950\.00/payout\s*</div>", response.text)


# --- Starting allocated seed (#207) -----------------------------------------


def test_create_goal_with_seed_allocated_persists_and_renders(client: TestClient) -> None:
    channel_id = _create_channel(client, "Savings")
    response = client.post(
        "/goals",
        data={
            "name": "Imported Goal",
            "target": "1000",
            "months": "1",
            "channel_id": channel_id,
            "allocated": "300",
        },
    )
    assert response.status_code == 200
    assert "Imported Goal" in response.text
    # 300 / 1000 == 30% -- would still read 0% if the seed had been silently
    # dropped by GoalCreate the way it was before this field existed.
    assert "30%" in response.text


def test_seeded_goal_allocated_combines_with_real_contribution(client: TestClient) -> None:
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={
            "name": "Emergency Fund",
            "target": "1000",
            "months": "12",
            "channel_id": channel_id,
            "allocated": "300",
        },
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    # A real contribution must add on top of the seed, not overwrite it --
    # crud._recompute_goal_allocated is expected to land on
    # starting_allocated + sum(contributions) == 300 + 200 == 500 -> 50%.
    _contribute(client, goal_id, channel_id, cycle_id, "200")

    response = client.get("/goals")
    assert "50%" in response.text


def test_create_goal_without_allocated_defaults_to_zero(client: TestClient) -> None:
    # Matches real form behavior: an empty-string "allocated" field (the
    # add-goal row submits "" when left blank) must default cleanly rather
    # than erroring or landing on anything but zero.
    response = client.post(
        "/goals", data={"name": "No Seed", "target": "1000", "months": "1", "allocated": ""}
    )
    assert response.status_code == 200
    assert "No Seed" in response.text
    assert "0%" in response.text


# --- Freely editable allocated (#238) ---------------------------------------


def _update_goal(
    client: TestClient,
    goal_id: str,
    *,
    name: str = "Goal",
    target: str = "1000",
    months: str = "1",
    channel_id: str = "",
    allocated: str,
) -> None:
    response = client.patch(
        f"/goals/{goal_id}",
        data={
            "name": name,
            "target": target,
            "months": months,
            "channel_id": channel_id,
            "allocated": allocated,
        },
    )
    assert response.status_code == 200


def test_editing_allocated_updates_it_and_recomputes_starting_allocated(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={
            "name": "Emergency Fund",
            "target": "1000",
            "months": "1",
            "channel_id": channel_id,
            "allocated": "300",
        },
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    _contribute(client, goal_id, channel_id, cycle_id, "200")
    # starting_allocated=300, contributions=200 -> allocated=500 so far.

    # Edit allocated directly to 800. starting_allocated must be re-solved
    # to 800 - 200 (current contributions total) == 600, so the invariant
    # starting_allocated + contributions == allocated keeps holding.
    _update_goal(client, goal_id, channel_id=channel_id, allocated="800")

    db = TestingSessionLocal()
    try:
        goal_row = crud.list_goals(db, TEST_USER_ID)[0]
        assert float(goal_row.allocated) == 800.0
        assert float(goal_row.starting_allocated) == 600.0
    finally:
        db.close()

    response = client.get("/goals")
    assert "80%" in response.text


def test_contribution_after_editing_allocated_lands_on_exact_new_total(
    client: TestClient,
) -> None:
    """The core invariant the issue is about: editing `allocated` directly,
    then adding a further GoalContribution, must land on exactly
    new_allocated + new_contribution_amount -- not drift because
    starting_allocated was left stale."""
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={
            "name": "Emergency Fund",
            "target": "10000",
            "months": "1",
            "channel_id": channel_id,
            "allocated": "1000",
        },
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    _contribute(client, goal_id, channel_id, cycle_id, "500")
    # starting_allocated=1000, contributions=500 -> allocated=1500.

    _update_goal(client, goal_id, target="10000", channel_id=channel_id, allocated="4000")
    # starting_allocated re-solved to 4000 - 500 == 3500.

    _contribute(client, goal_id, channel_id, cycle_id, "600")
    # 3500 + (500 + 600) == 4600 == 4000 (the edited value) + 600 (the new
    # contribution) -- exactly what the issue's invariant promises.

    db = TestingSessionLocal()
    try:
        goal_row = crud.list_goals(db, TEST_USER_ID)[0]
        assert float(goal_row.allocated) == 4600.0
        assert float(goal_row.starting_allocated) == 3500.0
    finally:
        db.close()


def test_editing_allocated_to_same_value_does_not_drift_starting_allocated(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "Savings")
    cycle_id = _create_payout_template(client, 15)
    goal = client.post(
        "/goals",
        data={
            "name": "Emergency Fund",
            "target": "1000",
            "months": "1",
            "channel_id": channel_id,
            "allocated": "300",
        },
    )
    match = re.search(r'/goals/(\d+)"', goal.text)
    assert match is not None
    goal_id = match.group(1)

    _contribute(client, goal_id, channel_id, cycle_id, "200")
    # starting_allocated=300, contributions=200 -> allocated=500.

    # Saving the edit form without changing allocated (same value, 500)
    # repeatedly must not perturb starting_allocated at all.
    for _ in range(3):
        _update_goal(client, goal_id, channel_id=channel_id, allocated="500")

    db = TestingSessionLocal()
    try:
        goal_row = crud.list_goals(db, TEST_USER_ID)[0]
        assert float(goal_row.allocated) == 500.0
        assert float(goal_row.starting_allocated) == 300.0
    finally:
        db.close()


# --- Onboarding nudge (#138) --------------------------------------------------


def test_shows_nudge_when_no_goals_yet(client: TestClient) -> None:
    response = client.get("/goals")
    assert response.status_code == 200
    assert "nudge-banner" in response.text
    assert "Save toward something specific" in response.text


def test_nudge_disappears_once_a_goal_exists(client: TestClient) -> None:
    response = client.post(
        "/goals", data={"name": "Emergency Fund", "target": "1000", "months": "1"}
    )
    assert "nudge-banner" not in response.text


def test_dismissing_nudge_clears_it_even_while_still_empty(client: TestClient) -> None:
    response = client.post("/goals/nudge/dismiss")
    assert response.status_code == 200
    assert "nudge-banner" not in response.text

    response = client.get("/goals")
    assert "nudge-banner" not in response.text


def _only_goal() -> models.Goal:
    with TestingSessionLocal() as db:
        return db.query(models.Goal).one()


@pytest.mark.parametrize("round_up", [True, False])
def test_round_up_is_saved_from_the_add_and_edit_sheets(client: TestClient, round_up: bool) -> None:
    data = {"name": "Trip", "target": "1,000"}
    if round_up:
        data["round_up_to_hundred"] = "true"
    client.post("/goals", data=data)
    goal = _only_goal()
    assert goal.round_up_to_hundred is round_up

    # The sheet sends "false" ahead of the checkbox, so unticking saves too.
    edit = {"name": "Trip", "target": "1,000", "months": "2", "allocated": "0"}
    flipped = ["false"] if round_up else ["false", "true"]
    client.patch(f"/goals/{goal.id}", data={**edit, "round_up_to_hundred": flipped})
    assert _only_goal().round_up_to_hundred is not round_up

    client.patch(f"/goals/{goal.id}", data=edit)
    assert _only_goal().round_up_to_hundred is not round_up


def test_new_channels_and_categories_start_on_the_first_swatch(client: TestClient) -> None:
    page = client.get("/expenses").text

    assert 'value="#8a8a8a"' not in page
    assert page.count('value="#2f6d4f"') == 2
