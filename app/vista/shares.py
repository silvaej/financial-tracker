"""What each member owes each month.

A split is how one thing (the Vista's default, or a single bill or goal) is
divided. Changing one creates a pending split that takes over, from the next
month, once everyone it lists has accepted. Amounts are in cents throughout.
"""

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import event, func, select
from sqlalchemy.orm import ORMExecuteState, Session, selectinload

from app import crud, models
from app.vista import core
from app.vista.core import VistaError, add_months, cents, month_start

# member id -> account id -> item id -> cents
ShareTable = dict[int, dict[int, dict[int, int]]]


def items(
    db: Session, vista_id: int, month: date, kind: str | None = None
) -> list[models.VistaItem]:
    """The bills and goals that count in a month."""
    stmt = (
        select(models.VistaItem)
        .where(
            models.VistaItem.vista_id == vista_id,
            models.VistaItem.starts <= month,
            (models.VistaItem.ends.is_(None)) | (models.VistaItem.ends > month),
        )
        .options(selectinload(models.VistaItem.account))
        .order_by(models.VistaItem.due_day, models.VistaItem.id)
    )
    if kind:
        stmt = stmt.where(models.VistaItem.kind == kind)
    return list(db.scalars(stmt))


def share_month(db: Session, vista_id: int, today: date) -> date:
    """The month whose shares are being collected: this one while a bill is
    still due in it, then the next."""
    month = month_start(today)
    this_month = items(db, vista_id, month, "bill")
    if any((i.due_day or 0) >= today.day for i in this_month):
        return month
    following = add_months(month, 1)
    if this_month or items(db, vista_id, following, "bill"):
        return following
    return month


def anything_sent(db: Session, vista_id: int, month: date) -> bool:
    return (
        db.scalar(
            select(func.count())
            .select_from(models.VistaTransfer)
            .where(
                models.VistaTransfer.vista_id == vista_id,
                models.VistaTransfer.month == month,
                models.VistaTransfer.sent_on.is_not(None),
                models.VistaTransfer.rejected.is_(False),
            )
        )
        or 0
    ) > 0


def _splits(db: Session, vista_id: int) -> list[models.VistaSplit]:
    return list(
        db.scalars(
            select(models.VistaSplit)
            .where(models.VistaSplit.vista_id == vista_id)
            .options(selectinload(models.VistaSplit.shares))
            .order_by(models.VistaSplit.starts, models.VistaSplit.id)
        )
    )


def _in_force(
    splits: list[models.VistaSplit], item_id: int | None, month: date
) -> models.VistaSplit | None:
    found = None
    for split in splits:
        if split.item_id == item_id and split.status == "active" and split.starts <= month:
            found = split
    return found


def default_split(db: Session, vista_id: int, month: date) -> models.VistaSplit | None:
    return _in_force(_splits(db, vista_id), None, month)


def item_split(db: Session, vista_id: int, item_id: int, month: date) -> models.VistaSplit | None:
    """The bill's or goal's own split, if it has one."""
    split = _in_force(_splits(db, vista_id), item_id, month)
    return split if split is not None and split.kind != "default" else None


def pending_splits(db: Session, vista_id: int) -> list[models.VistaSplit]:
    return [s for s in _splits(db, vista_id) if s.status == "pending"]


def _divide(total: int, weights: dict[int, int], whole: int) -> dict[int, int]:
    """`total` in proportion to `weights` out of `whole`, leftover cents going
    to members in the order they joined (their ids)."""
    out = {m: total * w // whole for m, w in weights.items()}
    left = total * sum(weights.values()) // whole - sum(out.values())
    for member_id in sorted(m for m, w in weights.items() if w):
        if left <= 0:
            break
        out[member_id] += 1
        left -= 1
    return out


def _item_amount(db: Session, item: models.VistaItem, month: date) -> int:
    """What an item asks for in a month. A goal stops at its target."""
    if item.kind == "bill":
        return cents(item.amount)
    left = cents(item.target) - saved(db, item.id, before=month)
    return max(0, min(cents(item.amount), left))


def saved(
    db: Session, item_id: int, before: date | None = None, member_id: int | None = None
) -> int:
    """What has been sent towards a goal."""
    stmt = (
        select(func.coalesce(func.sum(models.VistaTransferItem.amount), 0))
        .join(
            models.VistaTransfer,
            models.VistaTransfer.id == models.VistaTransferItem.transfer_id,
        )
        .where(
            models.VistaTransferItem.item_id == item_id,
            models.VistaTransfer.sent_on.is_not(None),
            models.VistaTransfer.rejected.is_(False),
        )
    )
    if before is not None:
        stmt = stmt.where(models.VistaTransfer.month < before)
    if member_id is not None:
        stmt = stmt.where(models.VistaTransfer.member_id == member_id)
    return cents(db.scalar(stmt))


# A page asks for the same month's table once per bill, goal and member, so it
# is kept on the session until something is written.
_CACHE = "vista_share_tables"


@event.listens_for(Session, "after_flush")
def _forget_on_flush(session: Session, context: object) -> None:
    session.info.pop(_CACHE, None)


@event.listens_for(Session, "after_commit")
@event.listens_for(Session, "after_rollback")
def _forget_on_end(session: Session) -> None:
    session.info.pop(_CACHE, None)


@event.listens_for(Session, "do_orm_execute")
def _forget_on_bulk_write(state: ORMExecuteState) -> None:
    if not state.is_select:
        state.session.info.pop(_CACHE, None)


def _table(
    db: Session,
    vista_id: int,
    month: date,
    proposed: models.VistaSplit | None,
) -> ShareTable:
    splits = _splits(db, vista_id)
    paying = {m.id for m in core.members(db, vista_id) if m.pays_from <= month}
    everyone = {m.id: m for m in core.all_members(db, vista_id)}
    out: ShareTable = {m: {} for m in paying}
    month_items = items(db, vista_id, month)
    amounts = {i.id: _item_amount(db, i, month) for i in month_items}

    def rule(item_id: int | None) -> models.VistaSplit | None:
        if proposed is not None and proposed.item_id == item_id:
            return proposed
        return _in_force(splits, item_id, month)

    def put(member_id: int, item: models.VistaItem, value: int) -> None:
        if member_id in paying and value > 0:
            out[member_id].setdefault(item.account_id, {})[item.id] = value

    base = rule(None)
    default_fixed: list[models.VistaItem] = []
    for item in month_items:
        split = rule(item.id)
        own = split is not None and split.kind != "default"
        if not own:
            split = base
        kind = split.kind if split is not None else "equal"
        amount = amounts[item.id]
        listed = [s for s in split.shares] if split is not None else []
        if kind == "percent":
            weights = {s.member_id: round(float(s.value) * 100) for s in listed}
            for member_id, value in _divide(amount, weights, 10000).items():
                put(member_id, item, value)
        elif kind == "fixed" and own:
            for share in listed:
                put(share.member_id, item, cents(share.value))
        elif kind == "fixed":
            default_fixed.append(item)
        else:
            # Someone who left is still counted until the others accept a new
            # split, so their part is left uncovered rather than moved on.
            ids = [
                s.member_id
                for s in listed
                if (m := everyone.get(s.member_id)) is not None and m.pays_from <= month
            ] or sorted(paying)
            if ids:
                for member_id, value in _divide(amount, dict.fromkeys(ids, 1), len(ids)).items():
                    put(member_id, item, value)

    # A fixed default is one sum per member, spread over what it covers.
    total = sum(amounts[i.id] for i in default_fixed)
    if total and base is not None:
        for share in base.shares:
            sum_ = cents(share.value)
            parts = [sum_ * amounts[i.id] // total for i in default_fixed]
            left = sum_ - sum(parts)
            for index, item in enumerate(default_fixed):
                extra = 1 if index < left else 0
                put(share.member_id, item, parts[index] + extra)
    return out


def table(
    db: Session,
    vista_id: int,
    month: date,
    proposed: models.VistaSplit | None = None,
) -> ShareTable:
    """Who owes what in a month, by account and item. `proposed` answers "what
    if this pending split were in force". Don't change what it returns."""
    if proposed is not None or db.new or db.dirty or db.deleted:
        return _table(db, vista_id, month, proposed)
    cache = db.info.setdefault(_CACHE, {})
    if (vista_id, month) not in cache:
        cache[vista_id, month] = _table(db, vista_id, month, None)
    return cache[vista_id, month]


def total_of(shares: ShareTable, member_id: int) -> int:
    return sum(sum(by_item.values()) for by_item in shares.get(member_id, {}).values())


@dataclass
class Standing:
    """One member's month: what they owe, what they've sent, per account."""

    owed: dict[int, int] = field(default_factory=dict)
    sent: dict[int, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.owed.values())

    @property
    def paid(self) -> int:
        return sum(self.sent.values())

    def left(self, account_id: int) -> int:
        return max(0, self.owed.get(account_id, 0) - self.sent.get(account_id, 0))

    @property
    def outstanding(self) -> int:
        return sum(self.left(a) for a in self.owed)

    @property
    def status(self) -> str:
        if not self.paid:
            return "Not sent" if self.total else "Nothing due"
        return "Partly sent" if self.outstanding else "Sent"


def standings(db: Session, vista_id: int, month: date) -> dict[int, Standing]:
    out = {
        member_id: Standing(owed={a: sum(v.values()) for a, v in by_account.items()})
        for member_id, by_account in table(db, vista_id, month).items()
    }
    rows = db.scalars(
        select(models.VistaTransfer).where(
            models.VistaTransfer.vista_id == vista_id,
            models.VistaTransfer.month == month,
            models.VistaTransfer.sent_on.is_not(None),
            models.VistaTransfer.rejected.is_(False),
        )
    )
    for transfer in rows:
        standing = out.setdefault(transfer.member_id, Standing())
        standing.sent[transfer.account_id] = standing.sent.get(transfer.account_id, 0) + cents(
            transfer.amount
        )
    return out


# -- Changing a split ----------------------------------------------------------


def add_to_equal_splits(db: Session, vista_id: int, member_id: int) -> None:
    """A newcomer takes part in every equal split. Doesn't commit."""
    for split in _splits(db, vista_id):
        if (
            split.status in ("active", "pending")
            and split.kind in ("equal", "per_bill")
            and all(s.member_id != member_id for s in split.shares)
        ):
            split.shares.append(
                models.VistaSplitShare(member_id=member_id, accepted=split.status == "active")
            )


def _drop_pending(db: Session, vista_id: int, item_id: int | None) -> None:
    for split in _splits(db, vista_id):
        if split.status == "pending" and split.item_id == item_id:
            split.status = "dropped"


def _settle(db: Session, split: models.VistaSplit, today: date) -> None:
    """Put a split in force once everyone still here has accepted it."""
    here = {m.id for m in core.members(db, split.vista_id)}
    if all(s.accepted for s in split.shares if s.member_id in here):
        split.status = "active"
        split.starts = max(split.starts, add_months(share_month(db, split.vista_id, today), 1))


def propose(
    db: Session,
    proposer: models.VistaMember,
    item_id: int | None,
    kind: str,
    values: dict[int, float],
) -> None:
    """Ask for the default (no item) or one item to be split differently.
    Doesn't commit."""
    vista_id = proposer.vista_id
    today = crud.today_for(db, proposer.user_id)
    ids = [m.id for m in core.members(db, vista_id)]
    month = share_month(db, vista_id, today)
    if kind in ("percent", "fixed"):
        if any(values.get(m, 0) < 0 for m in ids):
            raise VistaError("A share can't be below zero.")
        total = sum(cents(values.get(m, 0)) for m in ids)
        if kind == "percent" and total != 10000:
            raise VistaError(f"Total {total / 100:g}%. It has to be 100%.")
    elif kind not in ("equal", "per_bill", "default"):
        raise VistaError("Choose a split.")
    current = _in_force(_splits(db, vista_id), item_id, add_months(month, 1))
    wanted = {m: cents(values.get(m, 0)) if kind in ("percent", "fixed") else 0 for m in ids}
    _drop_pending(db, vista_id, item_id)
    if item_id is not None and kind == "default" and (current is None or current.kind == "default"):
        return
    if (
        current is not None
        and current.kind == kind
        and {s.member_id: cents(s.value) for s in current.shares} == wanted
    ):
        return
    split = models.VistaSplit(
        vista_id=vista_id,
        item_id=item_id,
        kind=kind,
        status="pending",
        starts=add_months(month, 1),
        proposed_by=proposer.id,
    )
    for member_id in ids:
        split.shares.append(
            models.VistaSplitShare(
                member_id=member_id,
                value=wanted[member_id] / 100,
                accepted=member_id == proposer.id,
            )
        )
    db.add(split)
    db.flush()
    _settle(db, split, today)


def propose_without(db: Session, gone: models.VistaMember, today: date) -> None:
    """After someone leaves, offer each split that listed them again without
    them. Shares stay as they were until the others accept. Doesn't commit."""
    vista_id = gone.vista_id
    here = core.members(db, vista_id)
    ids = [m.id for m in here]
    owner = next(m for m in here if m.is_owner)
    month = share_month(db, vista_id, today)
    splits = _splits(db, vista_id)
    targets = {s.item_id for s in splits}
    for item_id in targets:
        current = _in_force(splits, item_id, add_months(month, 1))
        _drop_pending(db, vista_id, item_id)
        if current is None or all(s.member_id != gone.id for s in current.shares):
            continue
        kept = {s.member_id: float(s.value) for s in current.shares if s.member_id in ids}
        if current.kind == "percent":
            whole = sum(round(v * 100) for v in kept.values())
            if not whole:
                kept = dict.fromkeys(ids, 1.0)
                whole = len(ids) * 100
            scaled = _divide(10000, {m: round(v * 100) for m, v in kept.items()}, whole)
            kept = {m: v / 100 for m, v in scaled.items()}
        elif current.kind == "fixed":
            gone_value = next(cents(s.value) for s in current.shares if s.member_id == gone.id)
            extra = _divide(gone_value, dict.fromkeys(ids, 1), len(ids))
            kept = {m: (cents(kept.get(m, 0)) + extra[m]) / 100 for m in ids}
        split = models.VistaSplit(
            vista_id=vista_id,
            item_id=item_id,
            kind=current.kind,
            status="pending",
            starts=add_months(month, 1),
            proposed_by=owner.id,
        )
        for member_id in ids:
            split.shares.append(
                models.VistaSplitShare(
                    member_id=member_id,
                    value=kept.get(member_id, 0),
                    accepted=len(ids) == 1,
                )
            )
        db.add(split)
        db.flush()
        _settle(db, split, today)


def _pending_for(db: Session, member: models.VistaMember, split_id: int) -> models.VistaSplit:
    split = db.get(models.VistaSplit, split_id)
    if split is None or split.vista_id != member.vista_id or split.status != "pending":
        raise crud.OwnershipError("That change is no longer waiting.")
    return split


def answer(db: Session, vista_id: int, user_id: int, split_id: int, accept: bool) -> None:
    member = core.membership(db, vista_id, user_id)
    split = _pending_for(db, member, split_id)
    share = next((s for s in split.shares if s.member_id == member.id), None)
    if share is None:
        raise crud.OwnershipError("That change is no longer waiting.")
    share.accepted = accept
    share.declined = not accept
    if accept:
        _settle(db, split, crud.today_for(db, user_id))
    db.commit()


def cancel(db: Session, vista_id: int, user_id: int, split_id: int) -> None:
    member = core.membership(db, vista_id, user_id)
    split = _pending_for(db, member, split_id)
    if split.proposed_by != member.id and not member.is_owner:
        raise VistaError("Only the person who asked can cancel it.")
    split.status = "dropped"
    db.commit()
