import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal

FRAGMENT = {"HX-Request": "true"}


def _channel(db_name: str = "Payroll") -> int:
    db = TestingSessionLocal()
    try:
        channel = models.Channel(user_id=TEST_USER_ID, name=db_name, color="#8a8a8a")
        db.add(channel)
        db.commit()
        return channel.id
    finally:
        db.close()


def _template(day: int, channel_id: int) -> int:
    db = TestingSessionLocal()
    try:
        template = models.PayoutTemplate(
            user_id=TEST_USER_ID,
            payout_day=day,
            income_amount=1000,
            receiving_channel_id=channel_id,
        )
        db.add(template)
        db.commit()
        return template.id
    finally:
        db.close()


def _bill(name: str, amount: float, channel_id: int, template_id: int | None) -> None:
    db = TestingSessionLocal()
    try:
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
    finally:
        db.close()


def _upcoming() -> list[str]:
    db = TestingSessionLocal()
    try:
        return [e.name for e in crud.overview_page_data(db, TEST_USER_ID)["upcoming_expenses"]]
    finally:
        db.close()


def test_next_payout_is_the_soonest_one_still_ahead() -> None:
    templates = [models.PayoutTemplate(payout_day=day) for day in (15, 30)]

    def next_on(today: date) -> tuple[int, date]:
        found = crud.next_payout_occurrence(templates, today)
        assert found is not None
        return found[0][0].payout_day, found[1]

    assert next_on(date(2026, 3, 15)) == (15, date(2026, 3, 15))
    assert next_on(date(2026, 3, 16)) == (30, date(2026, 3, 30))
    assert next_on(date(2026, 2, 16)) == (30, date(2026, 2, 28))
    assert next_on(date(2026, 12, 31)) == (15, date(2027, 1, 15))
    assert crud.next_payout_occurrence([], date(2026, 1, 1)) is None


def test_upcoming_lists_only_the_named_payouts_bills() -> None:
    today = date.today().day
    channel_id = _channel()
    named = _template(today, channel_id)
    other = _template(1 if today != 1 else 2, channel_id)
    _bill("Named bill", 100, channel_id, named)
    _bill("Other bill", 200, channel_id, other)

    assert _upcoming() == ["Named bill"]


def test_upcoming_keeps_legacy_bills_with_the_earliest_payout() -> None:
    channel_id = _channel()
    _template(date.today().day, channel_id)
    _bill("Legacy bill", 100, channel_id, None)

    assert _upcoming() == ["Legacy bill"]


def _one_time(name: str, on: date, channel_id: int, template_id: int) -> None:
    db = TestingSessionLocal()
    try:
        data = schemas.OneTimeExpenseCreate(
            name=name,
            amount=50,
            date=on,
            channel_id=channel_id,
            payout_template_id=template_id,
        )
        crud.create_one_time_expense(db, data, TEST_USER_ID)
        db.commit()
    finally:
        db.close()


def _freeze(monkeypatch: pytest.MonkeyPatch, today: date) -> None:
    class Frozen(date):
        @classmethod
        def today(cls) -> "Frozen":
            return cls(today.year, today.month, today.day)

    monkeypatch.setattr(crud, "date", Frozen)


def _overview() -> tuple[str, list[str], float]:
    db = TestingSessionLocal()
    try:
        data = crud.overview_page_data(db, TEST_USER_ID)
        return (
            data["next_payout_label"],
            [e.name for e in data["upcoming_expenses"]],
            data["upcoming_expenses_total"],
        )
    finally:
        db.close()


def test_upcoming_skips_one_time_expenses_already_on_an_earlier_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel_id = _channel()
    template_id = _template(15, channel_id)
    _one_time("On the December board", date(2026, 12, 29), channel_id, template_id)
    _one_time("On the January board", date(2027, 1, 15), channel_id, template_id)

    _freeze(monkeypatch, date(2026, 12, 29))

    assert _overview() == ("15th", ["On the January board"], 50)


def test_upcoming_places_a_one_time_expense_by_its_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel_id = _channel()
    template_id = _template(30, channel_id)
    # Dec 3 comes out of the Nov 30 board.
    _one_time("Early December", date(2026, 12, 3), channel_id, template_id)

    _freeze(monkeypatch, date(2026, 11, 20))
    assert _overview()[1] == ["Early December"]
    _freeze(monkeypatch, date(2026, 12, 3))
    assert _overview()[1] == []


def test_upcoming_names_every_payout_landing_on_the_same_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel_id = _channel()
    thirtieth = _template(30, channel_id)
    last = _template(31, channel_id)
    _bill("Rent", 100, channel_id, thirtieth)
    _bill("Loan", 200, channel_id, last)
    _bill("Legacy", 5, channel_id, None)
    _one_time("Vet", date(2027, 4, 30), channel_id, last)

    _freeze(monkeypatch, date(2027, 4, 20))

    label, names, total = _overview()
    assert label == "30th & 31st"
    assert sorted(names) == ["Legacy", "Loan", "Rent", "Vet"]
    assert total == 355


def test_account_links_every_export(client: TestClient) -> None:
    text = client.get("/account", headers=FRAGMENT).text
    for name in ("channels", "payout-templates", "expenses", "one-time-expenses", "transfers"):
        link = re.search(rf'<a [^>]*href="/export/{name}\.csv"[^>]*>', text)
        assert link is not None
        assert 'hx-boost="false"' in link.group(0)


def test_one_asset_is_one_item(client: TestClient) -> None:
    response = client.post("/assets", data={"name": "Bike", "amount": "100"})
    assert "1 item<" in response.text
    assert 'data-unit="item"' in response.text


def test_payouts_over_the_limit_say_so(client: TestClient) -> None:
    channel_id = _channel()
    _template(5, channel_id)
    _template(20, channel_id)
    text = client.get("/expenses", headers=FRAGMENT).text
    assert "2 of 1" not in text
    assert "2 payouts, over the limit of 1" in text


def test_terms_keeps_the_invite_key(client: TestClient) -> None:
    text = client.get("/terms?invite_key=abc%26d").text
    assert text.count('href="/signup?invite_key=abc%26d"') == 2
    assert 'href="/signup"' in client.get("/terms").text
