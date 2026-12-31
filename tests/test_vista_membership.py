from datetime import date

from fastapi.testclient import TestClient

from app import crud, models
from app.vista import core, shares
from tests.conftest import TEST_USER_ID, TestingSessionLocal


def make_user(name: str, currency: str = "PHP") -> int:
    with TestingSessionLocal() as db:
        user = crud.create_user(db, f"{name.lower()}@example.com")
        user.display_name = name
        user.currency_code = currency
        db.commit()
        return user.id


def make_vista(user_id: int = TEST_USER_ID, name: str = "Family", split: str = "equal") -> int:
    with TestingSessionLocal() as db:
        user = db.get(models.User, user_id)
        assert user is not None
        return core.create_vista(db, user, name, split).id


def join(vista_id: int, user_id: int) -> None:
    with TestingSessionLocal() as db:
        vista = db.get(models.Vista, vista_id)
        user = db.get(models.User, user_id)
        assert vista is not None
        assert user is not None
        core.join(db, user, vista.invite_token)


def member_id(vista_id: int, user_id: int) -> int:
    with TestingSessionLocal() as db:
        return core.membership(db, vista_id, user_id).id


def names(vista_id: int) -> list[str]:
    with TestingSessionLocal() as db:
        return [m.name for m in core.members(db, vista_id)]


def test_create_shows_the_invite_link(client: TestClient) -> None:
    response = client.post("/vista", data={"name": "Family", "split": "equal"})

    assert "Family is ready" in response.text
    assert "/vista/join/" in response.text
    assert names(1) == ["test"]


def test_create_needs_a_name_and_stops_at_three(client: TestClient) -> None:
    assert client.post("/vista", data={"name": "  "}).status_code == 422
    for name in ("One", "Two", "Three"):
        make_vista(name=name)

    response = client.post("/vista", data={"name": "Four"})

    assert response.status_code == 422
    assert "up to 3" in response.json()["detail"]


def test_join_by_link(client: TestClient) -> None:
    jamie = make_user("Jamie")
    vista_id = make_vista(jamie)
    with TestingSessionLocal() as db:
        token = db.get(models.Vista, vista_id).invite_token  # type: ignore[union-attr]

    assert "Join Family" in client.get(f"/vista/join/{token}").text
    response = client.post(f"/vista/join/{token}", follow_redirects=False)

    assert response.headers["location"] == f"/vista/{vista_id}"
    assert names(vista_id) == ["Jamie", "test"]
    assert client.get("/vista/join/nope").status_code == 404


def test_join_needs_the_same_currency(client: TestClient) -> None:
    jamie = make_user("Jamie", currency="USD")
    vista_id = make_vista(jamie)
    with TestingSessionLocal() as db:
        token = db.get(models.Vista, vista_id).invite_token  # type: ignore[union-attr]

    assert "uses USD" in client.get(f"/vista/join/{token}").text
    assert client.post(f"/vista/join/{token}").status_code == 422


def test_a_vista_you_are_not_in_is_not_found(client: TestClient) -> None:
    vista_id = make_vista(make_user("Jamie"))

    assert client.get(f"/vista/{vista_id}/members").status_code == 404
    assert client.post(f"/vista/{vista_id}/leave").status_code == 404
    assert client.post(f"/vista/{vista_id}/delete").status_code == 404


def test_members_page_and_switcher(client: TestClient, signed_in: None) -> None:
    vista_id = make_vista()
    join(vista_id, make_user("Jamie"))

    page = client.get(f"/vista/{vista_id}/members").text

    assert "2 in Family" in page
    assert "Invite members" in page
    assert "Owner · 2 members" in page
    assert f'href="/vista/{vista_id}/accounts"' in page
    home = client.get("/").text
    assert "Owner · 2 members" in home
    assert "1 of 3 used" in home


def test_only_the_owner_manages_members(client: TestClient) -> None:
    jamie = make_user("Jamie")
    vista_id = make_vista(jamie)
    join(vista_id, TEST_USER_ID)

    owner = member_id(vista_id, jamie)
    assert client.delete(f"/vista/{vista_id}/members/{owner}").status_code == 422
    assert client.post(f"/vista/{vista_id}/members/{owner}/owner").status_code == 422
    assert client.post(f"/vista/{vista_id}/split", data={"kind": "equal"}).status_code == 422
    assert client.post(f"/vista/{vista_id}/delete").status_code == 422


def test_removing_a_member_retires_the_link(client: TestClient) -> None:
    vista_id = make_vista()
    jamie = make_user("Jamie")
    join(vista_id, jamie)
    with TestingSessionLocal() as db:
        token = db.get(models.Vista, vista_id).invite_token  # type: ignore[union-attr]

    client.delete(f"/vista/{vista_id}/members/{member_id(vista_id, jamie)}")

    assert names(vista_id) == ["test"]
    assert client.get(f"/vista/join/{token}").status_code == 404


def test_the_owner_leaving_passes_ownership_on(client: TestClient) -> None:
    vista_id = make_vista()
    jamie = make_user("Jamie")
    join(vista_id, jamie)

    assert "You left Family" in client.post(f"/vista/{vista_id}/leave").text

    with TestingSessionLocal() as db:
        assert core.membership(db, vista_id, jamie).is_owner


def test_the_last_member_leaving_deletes_the_vista(client: TestClient) -> None:
    vista_id = make_vista()

    client.post(f"/vista/{vista_id}/leave")

    with TestingSessionLocal() as db:
        assert db.get(models.Vista, vista_id) is None


def test_deleting_an_account_keeps_the_name_and_hands_over(client: TestClient) -> None:
    jamie = make_user("Jamie")
    vista_id = make_vista(jamie)
    join(vista_id, TEST_USER_ID)

    with TestingSessionLocal() as db:
        crud.delete_user_and_data(db, jamie)
        everyone = core.all_members(db, vista_id)
        assert [(m.name, m.user_id, m.is_owner) for m in everyone] == [
            ("Jamie", None, False),
            ("test", TEST_USER_ID, True),
        ]


def test_a_split_change_waits_for_everyone(client: TestClient) -> None:
    vista_id = make_vista()
    jamie = make_user("Jamie")
    join(vista_id, jamie)
    me, them = member_id(vista_id, TEST_USER_ID), member_id(vista_id, jamie)

    page = client.post(
        f"/vista/{vista_id}/split",
        data={"kind": "percent", f"percent_{me}": "60", f"percent_{them}": "40"},
    ).text

    assert "Waiting for Jamie to accept" in page
    with TestingSessionLocal() as db:
        october = date(2026, 10, 1)
        split = shares.pending_splits(db, vista_id)[0]
        assert shares.default_split(db, vista_id, october).kind == "equal"  # type: ignore[union-attr]
        shares.answer(db, vista_id, jamie, split.id, True)
        assert shares.default_split(db, vista_id, date(2026, 9, 1)).kind == "equal"  # type: ignore[union-attr]
        assert shares.default_split(db, vista_id, october).kind == "percent"  # type: ignore[union-attr]


def test_percentages_must_add_up(client: TestClient) -> None:
    vista_id = make_vista()
    me = member_id(vista_id, TEST_USER_ID)

    response = client.post(
        f"/vista/{vista_id}/split", data={"kind": "percent", f"percent_{me}": "90"}
    )

    assert response.status_code == 422
    assert "100%" in response.json()["detail"]
