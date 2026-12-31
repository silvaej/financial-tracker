"""Receipts on a share, and the owner turning one down. Only the sender and the
owner ever see a receipt."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, models
from app.vista import core
from app.vista.core import VistaError

MAX_FILES = 5


def add(db: Session, row: models.VistaTransfer, files: list[tuple[str, bytes, str]]) -> None:
    """Attach (name, data, mimetype) files to the sender's share."""
    if len(row.receipts) + len(files) > MAX_FILES:
        raise VistaError(f"Attach up to {MAX_FILES} files to a share.")
    for name, data, mimetype in files:
        row.receipts.append(models.VistaReceipt(filename=name[-100:], data=data, mimetype=mimetype))
    db.commit()


def remove(db: Session, row: models.VistaTransfer, receipt_id: int) -> None:
    receipt = next((r for r in row.receipts if r.id == receipt_id), None)
    if receipt is None:
        raise crud.OwnershipError("Receipt not found.")
    row.receipts.remove(receipt)
    db.commit()


def view(db: Session, vista_id: int, user_id: int, receipt_id: int) -> models.VistaReceipt:
    member = core.membership(db, vista_id, user_id)
    receipt = db.get(models.VistaReceipt, receipt_id)
    row = db.get(models.VistaTransfer, receipt.transfer_id) if receipt is not None else None
    if (
        receipt is None
        or row is None
        or row.vista_id != vista_id
        or not (member.is_owner or row.member_id == member.id)
    ):
        raise crud.OwnershipError("Receipt not found.")
    return receipt


def _sent_row(db: Session, vista_id: int, user_id: int, transfer_id: int) -> models.VistaTransfer:
    core.require_owner(core.membership(db, vista_id, user_id), "reject a share")
    row = db.get(models.VistaTransfer, transfer_id)
    if row is None or row.vista_id != vista_id or row.sent_on is None:
        raise crud.OwnershipError("Share not found.")
    return row


def reject(db: Session, vista_id: int, user_id: int, transfer_id: int, reason: str) -> None:
    """The share goes back to not sent and leaves the balance."""
    row = _sent_row(db, vista_id, user_id, transfer_id)
    reason = reason.strip()
    if len(reason) > 200:
        raise VistaError("Use 200 characters or fewer for the reason.")
    row.rejected = True
    row.reject_reason = reason or None
    db.commit()


def unreject(db: Session, vista_id: int, user_id: int, transfer_id: int) -> None:
    row = _sent_row(db, vista_id, user_id, transfer_id)
    row.rejected = False
    row.reject_reason = None
    db.commit()


def checks(db: Session, vista_id: int) -> list[models.VistaTransfer]:
    """Shares with a receipt to look at, sent or turned down."""
    with_files = select(models.VistaReceipt.transfer_id)
    return list(
        db.scalars(
            select(models.VistaTransfer)
            .where(
                models.VistaTransfer.vista_id == vista_id,
                models.VistaTransfer.sent_on.is_not(None),
                models.VistaTransfer.id.in_(with_files),
            )
            .order_by(models.VistaTransfer.id)
        )
    )
