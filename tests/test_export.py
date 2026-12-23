import re
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app import crud
from tests.conftest import payout_id


def _create_channel(client: TestClient, name: str, color: str = "#8a8a8a") -> str:
    response = client.post("/channels", data={"name": name, "color": color})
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
    matches = re.findall(r"/payout-templates/(\d+)", response.text)
    assert matches
    return matches[-1]


def _board_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-payout-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_export_channels_csv(client: TestClient) -> None:
    _create_channel(client, "BPI", "#B8122B")

    response = client.get("/export/channels.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="channels.csv"'
    assert "Name,Color,Type,Actual Balance" in response.text
    assert "BPI,#B8122B" in response.text


def test_export_channels_csv_includes_current_amount(client: TestClient) -> None:
    """Regression test for #214: the channel export silently dropped
    current_amount (the "Actual balance" field) even though it's real
    user-entered data a "download my data" export should include."""
    channel_id = _create_channel(client, "GCash", "#0072CE")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "GCash", "color": "#0072CE", "current_amount": "4250.75"},
    )

    response = client.get("/export/channels.csv")

    assert response.status_code == 200
    assert "GCash,#0072CE,,4250.75" in response.text


def test_export_payout_templates_csv(client: TestClient) -> None:
    channel_id = _create_channel(client, "GCash", "#0072CE")
    _create_payout_template(client, 15, "1000", channel_id)

    response = client.get("/export/payout-templates.csv")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="payout-templates.csv"'
    assert "Payout Day,Income Amount,Receiving Channel" in response.text
    assert "15th,1000.00,GCash" in response.text


def test_export_expenses_csv(client: TestClient) -> None:
    channel_id = _create_channel(client, "BDO", "#003DA5")

    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Meralco",
            "amount": "1500",
            "channel_id": channel_id,
        },
    )

    response = client.get("/export/expenses.csv")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="expenses.csv"'
    assert "Name,Amount,Channel" in response.text
    assert "Meralco,1500.00,BDO" in response.text


def test_export_one_time_expenses_csv(client: TestClient) -> None:
    # OneTimeExpense's exported "Month" comes straight from its own `date`
    # (#240 phase 5a) -- independent of today's real date, unlike Transfer's
    # below -- so a fixed date here is deterministic.
    channel_id = _create_channel(client, "BDO", "#003DA5")

    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": channel_id,
            "date": "2026-09-10",
        },
    )

    response = client.get("/export/one-time-expenses.csv")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="one-time-expenses.csv"'
    assert "Name,Amount,Date,Month,Channel,Category" in response.text
    assert "Vet Visit,1500.00,2026-09-10,September 2026,BDO," in response.text


def test_export_transfers_csv(client: TestClient) -> None:
    # payout_day=today.day guarantees the payout template's own Payout (and
    # therefore the Transfer anchored to #240 phase 5a's single current
    # CashFlowMonth) lands this exact month, so the expected "Month" label
    # is deterministic regardless of which day this test actually runs.
    today = datetime.now(UTC).date()
    from_id = _create_channel(client, "Maya", "#0FA968")
    to_id = _create_channel(client, "Savings", "#8a8a8a")
    _create_payout_template(client, today.day, "1000", from_id)
    board_id = _board_id(client)

    client.post(
        "/transfers",
        data={
            "payout_id": board_id,
            "from_channel_id": from_id,
            "to_channel_id": to_id,
            "amount": "300",
        },
    )

    response = client.get("/export/transfers.csv")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="transfers.csv"'
    assert "Month,From Channel,To Channel,Amount" in response.text
    expected_month = crud.month_label(today.year, today.month)
    assert f"{expected_month},Maya,Savings,300.00" in response.text


def test_export_empty_data_returns_header_only(client: TestClient) -> None:
    response = client.get("/export/channels.csv")

    assert response.status_code == 200
    assert response.text.strip() == "Name,Color,Type,Actual Balance"


def test_export_channels_csv_sanitizes_formula_injection(client: TestClient) -> None:
    """Regression test for #74: a channel named starting with =, +, -, or @
    would otherwise trigger formula execution when the exported CSV is
    opened in Excel/Google Sheets."""
    _create_channel(client, "=1+1", "#8a8a8a")
    _create_channel(client, "+1234", "#111111")
    _create_channel(client, "-1234", "#222222")
    _create_channel(client, "@SUM(A1:A1)", "#333333")

    response = client.get("/export/channels.csv")

    assert response.status_code == 200
    assert "'=1+1" in response.text
    assert "'+1234" in response.text
    assert "'-1234" in response.text
    assert "'@SUM(A1:A1)" in response.text
    # The raw, unprefixed forms must not appear anywhere in the output.
    assert "\n=1+1" not in response.text
    assert ",=1+1" not in response.text
