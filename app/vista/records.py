"""Shared accounts and bills. Any member can add and change them; only the
owner marks a bill paid or corrects a balance."""

import calendar
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.vista import core, shares
from app.vista.core import VistaError, add_months, cents, money, month_start

ACCOUNT_TYPES = {"Bank": "Bank", "E-wallet": "E-wallet"}


def due_date(item: models.VistaItem, month: date) -> date:
    last = calendar.monthrange(month.year, month.month)[1]
    return month.replace(day=min(item.due_day or last, last))


def _name(value: str, what: str) -> str:
    value = value.strip()
    if not value:
        raise VistaError(f"Give the {what} a name.")
    if len(value) > 100:
        raise VistaError("Use 100 characters or fewer for the name.")
    return value


def _amount(value: float, what: str = "amount", zero: bool = False) -> float:
    value = round(value, 2)
    if not value <= schemas.MAX_MONEY:
        raise VistaError(crud.AMOUNT_TOO_LARGE)
    if value < 0 or (not zero and value == 0):
        raise VistaError(f"Enter the {what} as more than zero.")
    return value


# -- Accounts ------------------------------------------------------------------


def accounts(db: Session, vista_id: int) -> list[models.VistaAccount]:
    return list(
        db.scalars(
            select(models.VistaAccount)
            .where(models.VistaAccount.vista_id == vista_id)
            .order_by(models.VistaAccount.id)
        )
    )


def account(db: Session, vista_id: int, account_id: int | None) -> models.VistaAccount:
    row = db.get(models.VistaAccount, account_id) if account_id is not None else None
    if row is None or row.vista_id != vista_id:
        raise crud.OwnershipError("Shared account not found.")
    return row


def _sum(db: Session, stmt: object) -> int:
    return cents(db.scalar(stmt))  # type: ignore[call-overload]


def parts(db: Session, account_row: models.VistaAccount) -> dict[str, int]:
    """What makes up a balance, in cents."""
    transfer = models.VistaTransfer
    return {
        "start": cents(account_row.start_amount),
        "sent": _sum(
            db,
            select(func.coalesce(func.sum(transfer.amount), 0)).where(
                transfer.account_id == account_row.id,
                transfer.sent_on.is_not(None),
                transfer.rejected.is_(False),
            ),
        ),
        "paid": _sum(
            db,
            select(func.coalesce(func.sum(models.VistaBillPayment.amount), 0)).where(
                models.VistaBillPayment.account_id == account_row.id
            ),
        ),
        "correction": _sum(
            db,
            select(func.coalesce(func.sum(models.VistaCorrection.amount), 0)).where(
                models.VistaCorrection.account_id == account_row.id
            ),
        ),
    }


def balance(db: Session, account_row: models.VistaAccount) -> int:
    p = parts(db, account_row)
    return p["start"] + p["sent"] - p["paid"] + p["correction"]


def free(db: Session, account_row: models.VistaAccount) -> int:
    """The balance less what was sent there for goals still being saved for."""
    transfer, part = models.VistaTransfer, models.VistaTransferItem
    held = _sum(
        db,
        select(func.coalesce(func.sum(part.amount), 0))
        .join(transfer, transfer.id == part.transfer_id)
        .join(models.VistaItem, models.VistaItem.id == part.item_id)
        .where(
            transfer.account_id == account_row.id,
            transfer.sent_on.is_not(None),
            transfer.rejected.is_(False),
            models.VistaItem.kind == "goal",
            models.VistaItem.ends.is_(None),
        ),
    )
    return balance(db, account_row) - held


def _holder(db: Session, vista_id: int, holder_id: int | None) -> int | None:
    if holder_id is not None:
        core.other_member(db, vista_id, holder_id)
    return holder_id


def save_account(
    db: Session,
    member: models.VistaMember,
    account_id: int | None,
    *,
    name: str,
    account_type: str,
    holder_id: int | None,
    start_amount: float | None = None,
    qr: tuple[bytes, str] | None = None,
) -> models.VistaAccount:
    name = _name(name, "account")
    if account_type not in ACCOUNT_TYPES:
        raise VistaError("Choose a bank or an e-wallet.")
    holder_id = _holder(db, member.vista_id, holder_id)
    if account_id is None:
        row = models.VistaAccount(
            vista_id=member.vista_id,
            start_amount=_amount(start_amount or 0, "balance", zero=True),
        )
        db.add(row)
    else:
        row = account(db, member.vista_id, account_id)
    row.name, row.account_type, row.holder_id = name, account_type, holder_id
    if qr is not None:
        row.qr_data, row.qr_mimetype = qr
    db.commit()
    return row


def correct(db: Session, member: models.VistaMember, account_id: int, shows: float) -> None:
    core.require_owner(member, "correct a balance")
    row = account(db, member.vista_id, account_id)
    delta = cents(_amount(shows, "balance", zero=True)) - balance(db, row)
    if delta:
        db.add(
            models.VistaCorrection(
                account_id=row.id,
                amount=money(delta),
                made_on=crud.today_for(db, member.user_id),
                member_id=member.id,
            )
        )
        db.commit()


# -- Bills ---------------------------------------------------------------------


def item(db: Session, vista_id: int, item_id: int, kind: str) -> models.VistaItem:
    row = db.get(models.VistaItem, item_id)
    if row is None or row.vista_id != vista_id or row.kind != kind:
        raise crud.OwnershipError(f"That {kind} is no longer shared.")
    return row


def propose_item_split(
    db: Session,
    member: models.VistaMember,
    row: models.VistaItem,
    kind: str,
    values: dict[int, float],
) -> None:
    """A bill's or goal's own split. Like the default's, it waits for everyone."""
    if kind == "fixed":
        total = sum(cents(values.get(m.id, 0)) for m in core.members(db, row.vista_id))
        short = cents(row.amount) - total
        if short:
            symbol = crud.CURRENCY_SYMBOLS[member.vista.currency_code]
            side = "short of" if short > 0 else "over"
            raise VistaError(f"{symbol}{abs(short) / 100:,.2f} {side} the {row.kind}.")
    month = shares.share_month(db, row.vista_id, crud.today_for(db, member.user_id))
    base = shares.default_split(db, row.vista_id, add_months(month, 1))
    # "Equal" is the default itself while the default is equal.
    if kind == "equal" and (base is None or base.kind in ("equal", "per_bill")):
        kind = "default"
    shares.propose(db, member, row.id, kind, values)


def save_bill(
    db: Session,
    member: models.VistaMember,
    item_id: int | None,
    *,
    name: str,
    due_day: int,
    account_id: int | None,
    amount: float,
    split: str,
    values: dict[int, float],
) -> None:
    name = _name(name, "bill")
    if not 1 <= due_day <= 31:
        raise VistaError("Enter a day from 1 to 31.")
    amount = _amount(amount)
    paid_from = account(db, member.vista_id, account_id)
    if item_id is None:
        today = crud.today_for(db, member.user_id)
        month = shares.share_month(db, member.vista_id, today)
        if month == month_start(today) and due_day < today.day:
            month = add_months(month, 1)
        row = models.VistaItem(vista_id=member.vista_id, kind="bill", starts=month)
    else:
        row = item(db, member.vista_id, item_id, "bill")
    row.name, row.due_day, row.amount, row.account_id = name, due_day, amount, paid_from.id
    db.add(row)
    db.flush()
    propose_item_split(db, member, row, split, values)
    db.commit()


def save_goal(
    db: Session,
    member: models.VistaMember,
    item_id: int | None,
    *,
    name: str,
    target: float,
    monthly: float,
    account_id: int | None,
    split: str,
    values: dict[int, float],
) -> None:
    name = _name(name, "goal")
    target, monthly = _amount(target, "target"), _amount(monthly, "monthly amount")
    saved_in = account(db, member.vista_id, account_id)
    if item_id is None:
        today = crud.today_for(db, member.user_id)
        month = shares.share_month(db, member.vista_id, today)
        row = models.VistaItem(vista_id=member.vista_id, kind="goal", starts=month)
    else:
        row = item(db, member.vista_id, item_id, "goal")
    row.name, row.target, row.amount, row.account_id = name, target, monthly, saved_in.id
    db.add(row)
    db.flush()
    propose_item_split(db, member, row, split, values)
    db.commit()


def remove_item(db: Session, member: models.VistaMember, item_id: int, kind: str) -> None:
    """Stop counting a bill or goal. What was sent or paid stays on record."""
    row = item(db, member.vista_id, item_id, kind)
    today = crud.today_for(db, member.user_id)
    month = shares.share_month(db, member.vista_id, today)
    covered = db.scalar(
        select(func.count())
        .select_from(models.VistaTransferItem)
        .join(models.VistaTransfer)
        .where(
            models.VistaTransferItem.item_id == row.id,
            models.VistaTransfer.month == month,
        )
    )
    row.ends = add_months(month, 1) if covered else month
    for split in shares.pending_splits(db, member.vista_id):
        if split.item_id == row.id:
            split.status = "dropped"
    db.commit()


def payment(db: Session, item_id: int, month: date) -> models.VistaBillPayment | None:
    return db.scalar(
        select(models.VistaBillPayment).where(
            models.VistaBillPayment.item_id == item_id,
            models.VistaBillPayment.month == month,
        )
    )


def bills(db: Session, vista_id: int, today: date) -> list[tuple[models.VistaItem, date]]:
    """Each bill with the month its row is about: this month while it is
    unpaid, however late, then the month shares are being collected for."""
    current = month_start(today)
    upcoming = shares.share_month(db, vista_id, today)
    rows: dict[int, tuple[models.VistaItem, date]] = {}
    for row in shares.items(db, vista_id, upcoming, "bill"):
        rows[row.id] = (row, upcoming)
    for row in shares.items(db, vista_id, current, "bill"):
        if payment(db, row.id, current) is None:
            rows[row.id] = (row, current)
    return sorted(rows.values(), key=lambda pair: (due_date(*pair), pair[0].id))


def set_paid(
    db: Session, member: models.VistaMember, item_id: int, month: date, paid: bool
) -> None:
    core.require_owner(member, "mark a bill paid")
    row = item(db, member.vista_id, item_id, "bill")
    today = crud.today_for(db, member.user_id)
    if month not in (month_start(today), shares.share_month(db, member.vista_id, today)):
        raise VistaError("That month is closed.")
    existing = payment(db, row.id, month)
    if not paid:
        if existing is not None:
            db.delete(existing)
    elif existing is None:
        if free(db, row.account) < cents(row.amount):
            raise VistaError(f"{row.account.name} doesn’t have enough for {row.name}.")
        db.add(
            models.VistaBillPayment(
                item_id=row.id,
                account_id=row.account_id,
                month=month,
                amount=row.amount,
                paid_on=today,
            )
        )
    db.commit()
