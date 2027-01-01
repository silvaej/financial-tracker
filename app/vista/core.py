"""Who is in a Vista: creating, joining, leaving and ownership."""

import secrets
from datetime import date

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app import crud, models

MAX_VISTAS = 3
SPLIT_KINDS = {
    "equal": "Equal",
    "percent": "Percentages",
    "fixed": "Fixed amounts",
    "per_bill": "Per bill",
}


class VistaError(Exception):
    """A rule of the shared space was broken; the message is for the user."""


def cents(amount: float | None) -> int:
    return round(float(amount or 0) * 100)


def money(value: int) -> float:
    return value / 100


def month_start(day: date) -> date:
    return day.replace(day=1)


def add_months(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def display_name(user: models.User) -> str:
    return (user.display_name or user.email.split("@")[0])[:100]


def member_name(member: models.VistaMember) -> str:
    """The person's current name, or the one they left under."""
    return member.name


def initial(name: str) -> str:
    return (name.strip()[:1] or "?").upper()


def members(db: Session, vista_id: int) -> list[models.VistaMember]:
    """Current members, in the order they joined."""
    return list(
        db.scalars(
            select(models.VistaMember)
            .where(models.VistaMember.vista_id == vista_id, models.VistaMember.left_on.is_(None))
            .order_by(models.VistaMember.id)
        )
    )


def all_members(db: Session, vista_id: int) -> list[models.VistaMember]:
    return list(
        db.scalars(
            select(models.VistaMember)
            .where(models.VistaMember.vista_id == vista_id)
            .order_by(models.VistaMember.id)
        )
    )


def memberships(db: Session, user_id: int) -> list[models.VistaMember]:
    """The Vistas a user is in now, in the order they joined them."""
    return list(
        db.scalars(
            select(models.VistaMember)
            .where(models.VistaMember.user_id == user_id, models.VistaMember.left_on.is_(None))
            .order_by(models.VistaMember.id)
        )
    )


def membership(db: Session, vista_id: int, user_id: int) -> models.VistaMember:
    """The user's own membership. Every read and write of a Vista starts here:
    a Vista you aren't in is indistinguishable from one that doesn't exist."""
    member = db.scalar(
        select(models.VistaMember).where(
            models.VistaMember.vista_id == vista_id,
            models.VistaMember.user_id == user_id,
            models.VistaMember.left_on.is_(None),
        )
    )
    if member is None:
        raise crud.OwnershipError("Vista not found.")
    return member


def require_owner(member: models.VistaMember, action: str = "do that") -> None:
    if not member.is_owner:
        raise VistaError(f"Only the owner can {action}.")


def other_member(db: Session, vista_id: int, member_id: int) -> models.VistaMember:
    member = db.get(models.VistaMember, member_id)
    if member is None or member.vista_id != vista_id or member.left_on is not None:
        raise crud.OwnershipError("Member not found.")
    return member


def _require_room(db: Session, user_id: int) -> None:
    if len(memberships(db, user_id)) >= MAX_VISTAS:
        raise VistaError(f"You can be in up to {MAX_VISTAS} Vistas.")


def _new_token() -> str:
    return secrets.token_urlsafe(16)


def create_vista(db: Session, user: models.User, name: str, split: str) -> models.Vista:
    name = name.strip()
    if not name:
        raise VistaError("Give the Vista a name.")
    if len(name) > 60:
        raise VistaError("Use 60 characters or fewer for the name.")
    if split not in SPLIT_KINDS:
        raise VistaError("Choose a split.")
    _require_room(db, user.id)
    today = crud.today_for(db, user.id)
    month = month_start(today)
    vista = models.Vista(
        name=name,
        currency_code=user.currency_code,
        invite_token=_new_token(),
        created_on=today,
    )
    db.add(vista)
    db.flush()
    owner = models.VistaMember(
        vista_id=vista.id,
        user_id=user.id,
        name=display_name(user),
        is_owner=True,
        joined_on=today,
        pays_from=month,
    )
    db.add(owner)
    db.flush()
    # Percentages and fixed amounts need members to set them for, so a new
    # Vista starts equal and the owner proposes the rest from Members.
    kind = "per_bill" if split == "per_bill" else "equal"
    default = models.VistaSplit(
        vista_id=vista.id, kind=kind, status="active", starts=month, proposed_by=owner.id
    )
    default.shares.append(models.VistaSplitShare(member_id=owner.id, accepted=True))
    db.add(default)
    db.commit()
    return vista


def vista_for_token(db: Session, token: str) -> models.Vista | None:
    return db.scalar(select(models.Vista).where(models.Vista.invite_token == token))


def join(db: Session, user: models.User, token: str) -> models.Vista:
    from app.vista import shares

    vista = vista_for_token(db, token)
    if vista is None:
        raise crud.OwnershipError("That invite link no longer works.")
    if any(m.vista_id == vista.id for m in memberships(db, user.id)):
        return vista
    _require_room(db, user.id)
    if user.currency_code != vista.currency_code:
        raise VistaError(
            f"{vista.name} uses {vista.currency_code}. Change your currency in Account to join it."
        )
    today = crud.today_for(db, user.id)
    month = shares.share_month(db, vista.id, today)
    if shares.anything_sent(db, vista.id, month):
        month = add_months(month, 1)
    # Someone coming back keeps the row their past contributions are under.
    member = db.scalar(
        select(models.VistaMember).where(
            models.VistaMember.vista_id == vista.id, models.VistaMember.user_id == user.id
        )
    )
    if member is None:
        member = models.VistaMember(vista_id=vista.id, user_id=user.id)
        db.add(member)
    member.name = display_name(user)
    member.is_owner = False
    member.joined_on = today
    member.left_on = None
    member.pays_from = month
    db.flush()
    shares.add_to_equal_splits(db, vista.id, member.id)
    db.commit()
    return vista


def _depart(db: Session, member: models.VistaMember) -> None:
    """Take a member out, leaving what they put in. Doesn't commit."""
    from app.vista import shares

    today = crud.today_for(db, member.user_id)
    member.left_on = today
    was_owner = member.is_owner
    member.is_owner = False
    # Their personal payout and account stay their own business.
    db.execute(
        delete(models.VistaTransfer)
        .where(
            models.VistaTransfer.member_id == member.id,
            models.VistaTransfer.sent_on.is_(None),
        )
        .execution_options(synchronize_session="fetch")
    )
    db.execute(
        update(models.VistaAccount)
        .where(models.VistaAccount.holder_id == member.id)
        .values(holder_id=None)
    )
    db.flush()
    remaining = members(db, member.vista_id)
    if not remaining:
        delete_rows(db, member.vista_id)
        return
    if was_owner:
        secrets.choice(remaining).is_owner = True
        db.flush()
    shares.propose_without(db, member, today)


def leave(db: Session, vista_id: int, user_id: int) -> None:
    _depart(db, membership(db, vista_id, user_id))
    db.commit()


def leave_all(db: Session, user_id: int) -> None:
    """For an account being deleted. Doesn't commit."""
    for member in memberships(db, user_id):
        _depart(db, member)
    # Their payouts and accounts are about to go.
    unplot_all(db, user_id)
    db.execute(
        update(models.VistaMember).where(models.VistaMember.user_id == user_id).values(user_id=None)
    )


def remove_member(db: Session, vista_id: int, user_id: int, member_id: int) -> None:
    owner = membership(db, vista_id, user_id)
    require_owner(owner, "remove members")
    target = other_member(db, vista_id, member_id)
    if target.id == owner.id:
        raise VistaError("Leave the Vista instead.")
    _depart(db, target)
    # The old link would let them straight back in.
    owner.vista.invite_token = _new_token()
    db.commit()


def make_owner(db: Session, vista_id: int, user_id: int, member_id: int) -> None:
    owner = membership(db, vista_id, user_id)
    require_owner(owner, "transfer ownership")
    target = other_member(db, vista_id, member_id)
    if target.id != owner.id:
        owner.is_owner = False
        target.is_owner = True
        db.commit()


def delete_vista(db: Session, vista_id: int, user_id: int) -> None:
    owner = membership(db, vista_id, user_id)
    require_owner(owner, "delete the Vista")
    delete_rows(db, vista_id)
    db.commit()


def delete_rows(db: Session, vista_id: int) -> None:
    """Every row of a Vista, children first. Doesn't commit."""
    transfers = select(models.VistaTransfer.id).where(models.VistaTransfer.vista_id == vista_id)
    items = select(models.VistaItem.id).where(models.VistaItem.vista_id == vista_id)
    accounts = select(models.VistaAccount.id).where(models.VistaAccount.vista_id == vista_id)
    splits = select(models.VistaSplit.id).where(models.VistaSplit.vista_id == vista_id)
    for statement in (
        delete(models.VistaReceipt).where(models.VistaReceipt.transfer_id.in_(transfers)),
        delete(models.VistaTransferItem).where(models.VistaTransferItem.transfer_id.in_(transfers)),
        delete(models.VistaTransfer).where(models.VistaTransfer.vista_id == vista_id),
        delete(models.VistaBillPayment).where(models.VistaBillPayment.item_id.in_(items)),
        delete(models.VistaSplitShare).where(models.VistaSplitShare.split_id.in_(splits)),
        delete(models.VistaSplit).where(models.VistaSplit.vista_id == vista_id),
        delete(models.VistaItem).where(models.VistaItem.vista_id == vista_id),
        delete(models.VistaCorrection).where(models.VistaCorrection.account_id.in_(accounts)),
        delete(models.VistaAccount).where(models.VistaAccount.vista_id == vista_id),
        delete(models.VistaMember).where(models.VistaMember.vista_id == vista_id),
        delete(models.Vista).where(models.Vista.id == vista_id),
    ):
        db.execute(statement)


def unplot_all(db: Session, user_id: int) -> None:
    """Forget which payouts and accounts a user's shares came from, ahead of
    those being wiped. Doesn't commit."""
    mine = select(models.VistaMember.id).where(models.VistaMember.user_id == user_id)
    db.execute(
        update(models.VistaTransfer)
        .where(models.VistaTransfer.member_id.in_(mine))
        .values(payout_id=None, from_channel_id=None)
    )


def rename_everywhere(db: Session, user: models.User) -> None:
    """A changed display name shows in the user's Vistas too. Doesn't commit."""
    db.execute(
        update(models.VistaMember)
        .where(models.VistaMember.user_id == user.id, models.VistaMember.left_on.is_(None))
        .values(name=display_name(user))
    )
