import base64
import subprocess
import sys
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import crud, models
from app.vista import core, receipts, records
from tests.conftest import TEST_USER_ID, TestingSessionLocal
from tests.test_vista_bills import add_account, add_bill, owed, three_members


def personal(client: TestClient) -> tuple[int, int]:
    """A channel and a payout on the 22nd; returns the channel and its board."""
    client.post("/channels", data={"name": "Payroll", "color": "#2d55e8"})
    with TestingSessionLocal() as db:
        channel = crud.list_channels(db, TEST_USER_ID)[0].id
    client.post(
        "/payout-templates",
        data={"payout_day": "22", "income_amount": "32,000", "receiving_channel_id": str(channel)},
    )
    client.get("/cashflow")
    with TestingSessionLocal() as db:
        return channel, crud.list_payouts(db, TEST_USER_ID)[0].id


def shared(client: TestClient) -> tuple[int, int]:
    vista_id, _ = three_members()
    account = add_account(client, vista_id)
    add_bill(client, vista_id, account)
    return vista_id, account


def add_share(client: TestClient, vista_id: int, board: int, channel: int) -> str:
    response = client.post(
        f"/cashflow/{board}/shares",
        data={"vista_id": str(vista_id), "from_channel_id": str(channel)},
    )
    assert response.status_code == 200, response.text
    return response.text


def transfer_id(vista_id: int) -> int:
    with TestingSessionLocal() as db:
        return db.query(models.VistaTransfer).filter_by(vista_id=vista_id).one().id


def net(channel: int, board: int) -> float:
    with TestingSessionLocal() as db:
        return {c.id: n for c, n in crud.channel_balances(db, board, TEST_USER_ID)}[channel]


def test_a_share_is_added_to_a_payout_and_deducted(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, _ = shared(client)

    assert "Add Family to this payout" in client.get("/cashflow").text
    page = add_share(client, vista_id, board, channel)

    assert "Add Family to this payout" not in page
    assert "Your September share · Family bills" in page
    assert net(channel, board) == 26000
    assert client.get("/cashflow/pending").text.startswith("1")
    overview = client.get("/overview").text
    assert "Family share" in overview
    assert "send on Sep 22" in overview


def test_ticking_a_share_sends_it_to_the_shared_account(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, account = shared(client)
    add_share(client, vista_id, board, channel)
    row = transfer_id(vista_id)

    client.patch(f"/cashflow/shares/{row}/sent", data={"sent": "true"})

    with TestingSessionLocal() as db:
        assert records.balance(db, records.account(db, vista_id, account)) == 600000
    assert net(channel, board) == 26000
    assert "goes back to not sent" in client.get("/cashflow").text

    client.patch(f"/cashflow/shares/{row}/sent", data={"sent": "false"})
    assert client.delete(f"/cashflow/shares/{row}").status_code == 200
    assert net(channel, board) == 32000
    assert sum(owed(vista_id).values()) == 1800000


def test_mark_all_sent_includes_shares(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, _ = shared(client)
    add_share(client, vista_id, board, channel)

    client.post(f"/cashflow/{board}/steps/{channel}/sent")

    with TestingSessionLocal() as db:
        assert db.query(models.VistaTransfer).one().sent_on is not None


def test_leaving_keeps_what_was_sent_on_the_payout(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, _ = shared(client)
    add_share(client, vista_id, board, channel)
    client.patch(f"/cashflow/shares/{transfer_id(vista_id)}/sent", data={"sent": "true"})

    with TestingSessionLocal() as db:
        core.leave(db, vista_id, TEST_USER_ID)

    assert net(channel, board) == 26000
    assert "Family" in client.get("/cashflow").text
    assert client.delete(f"/cashflow/shares/{transfer_id(vista_id)}").status_code == 200
    assert net(channel, board) == 32000


def test_a_channel_with_a_share_cannot_be_deleted(client: TestClient) -> None:
    client.post("/channels", data={"name": "Spare", "color": "#2d55e8"})
    channel, board = personal(client)
    vista_id, _ = shared(client)
    with TestingSessionLocal() as db:
        other = [c.id for c in crud.list_channels(db, TEST_USER_ID) if c.id != channel][0]
    add_share(client, vista_id, board, other)

    client.delete(f"/channels/{other}")

    with TestingSessionLocal() as db:
        assert db.get(models.Channel, other) is not None


def test_someone_elses_share_is_not_found(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, account = shared(client)
    with TestingSessionLocal() as db:
        theirs = models.VistaTransfer(
            vista_id=vista_id,
            member_id=core.members(db, vista_id)[1].id,
            account_id=account,
            month=date(2026, 9, 1),
        )
        db.add(theirs)
        db.commit()
        row = theirs.id

    assert client.delete(f"/cashflow/shares/{row}").status_code == 404


@pytest.mark.parametrize("module", ["core", "shares", "records", "plot", "views"])
def test_any_vista_module_can_be_imported_first(module: str) -> None:
    subprocess.run([sys.executable, "-c", f"import app.vista.{module}"], check=True)


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def sent_with_receipt(client: TestClient) -> tuple[int, int, int, int]:
    """A sent share with a receipt: (channel, board, vista, transfer)."""
    channel, board = personal(client)
    vista_id, _ = shared(client)
    add_share(client, vista_id, board, channel)
    row = transfer_id(vista_id)
    client.patch(f"/cashflow/shares/{row}/sent", data={"sent": "true"})
    response = client.post(
        f"/cashflow/shares/{row}/receipts", files={"receipt": ("proof.png", PNG, "image/png")}
    )
    assert response.status_code == 200, response.text
    assert "proof.png" in response.text
    return channel, board, vista_id, row


def test_the_owner_checks_and_rejects_a_receipt(client: TestClient) -> None:
    channel, board, vista_id, row = sent_with_receipt(client)
    assert "Check receipt" in client.get(f"/vista/{vista_id}/bills").text

    page = client.post(
        f"/vista/{vista_id}/transfers/{row}/reject", data={"reason": "Wrong amount."}
    ).text

    assert "You rejected this share" in page
    assert sum(s for s in owed(vista_id).values()) == 1800000
    cashflow = client.get("/cashflow").text
    assert "Rejected by " in cashflow
    assert "the owner: Wrong amount. Send again with a new receipt." in cashflow
    assert net(channel, board) == 26000

    client.delete(f"/vista/{vista_id}/transfers/{row}/reject")
    assert "Rejected by " not in client.get("/cashflow").text


def test_sending_a_rejected_share_again_counts_it_once(client: TestClient) -> None:
    channel, board, vista_id, row = sent_with_receipt(client)
    client.post(f"/vista/{vista_id}/transfers/{row}/reject", data={"reason": ""})

    client.post(f"/cashflow/{board}/steps/{channel}/sent")

    with TestingSessionLocal() as db:
        items = db.query(models.VistaTransferItem).filter_by(transfer_id=row).all()
        assert [float(i.amount) for i in items] == [6000]


def test_only_the_sender_and_the_owner_see_a_receipt(client: TestClient) -> None:
    _, _, vista_id, row = sent_with_receipt(client)
    with TestingSessionLocal() as db:
        receipt = db.query(models.VistaReceipt).one().id
        others = core.members(db, vista_id)
        sam, jamie = others[2].user_id or 0, others[1]
        core.make_owner(db, vista_id, TEST_USER_ID, jamie.id)
        with pytest.raises(crud.OwnershipError):
            receipts.view(db, vista_id, sam, receipt)
        assert receipts.view(db, vista_id, jamie.user_id or 0, receipt).filename == "proof.png"

    assert client.get(f"/vista/{vista_id}/receipts/{receipt}").status_code == 200
    assert client.post(f"/vista/{vista_id}/transfers/{row}/reject").status_code == 422


def test_a_receipt_must_be_an_image_or_pdf(client: TestClient) -> None:
    channel, board = personal(client)
    vista_id, _ = shared(client)
    add_share(client, vista_id, board, channel)

    response = client.post(
        f"/cashflow/shares/{transfer_id(vista_id)}/receipts",
        files={"receipt": ("x.png", b"not an image", "image/png")},
    )

    assert response.status_code == 400
