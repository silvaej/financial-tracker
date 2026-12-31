"""A member's shares on their own Cash Flow. A plotted share is a VistaTransfer
tied to one of their payouts and accounts, which only they can see."""

import calendar
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import crud, models
from app.vista import core, records, shares
from app.vista.core import VistaError, add_months, cents, money


@dataclass
class Plotted:
    id: int
    payout_id: int
    channel_id: int
    amount: float
    sent: bool
    month: date
    vista: models.Vista
    account: models.VistaAccount
    note: str
    # False once they've left the Vista: the row is history they can remove.
    member: bool
    # Why the owner turned it down, while it has not been sent again.
    rejected: str | None
    receipts: list[tuple[int, str]]


class _Months:
    """Who owes what, worked out once per Vista and month."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._cache: dict[tuple[int, date], tuple] = {}

    def get(
        self, vista_id: int, month: date
    ) -> tuple[shares.ShareTable, dict[int, shares.Standing], dict[int, models.VistaItem]]:
        key = (vista_id, month)
        if key not in self._cache:
            self._cache[key] = (
                shares.table(self.db, vista_id, month),
                shares.standings(self.db, vista_id, month),
                {i.id: i for i in shares.items(self.db, vista_id, month)},
            )
        return self._cache[key]


def _transfers(db: Session, user_id: int | None) -> list[models.VistaTransfer]:
    mine = select(models.VistaMember.id).where(models.VistaMember.user_id == user_id)
    return list(
        db.scalars(
            select(models.VistaTransfer)
            .where(models.VistaTransfer.member_id.in_(mine))
            .options(
                selectinload(models.VistaTransfer.account),
                selectinload(models.VistaTransfer.member),
                selectinload(models.VistaTransfer.items),
                selectinload(models.VistaTransfer.receipts),
            )
            .order_by(models.VistaTransfer.id)
        )
    )


def _is_sent(row: models.VistaTransfer) -> bool:
    return row.sent_on is not None and not row.rejected


def _rejection(db: Session, row: models.VistaTransfer) -> str | None:
    if not row.rejected:
        return None
    owner = next(m for m in core.members(db, row.vista_id) if m.is_owner)
    reason = (row.reject_reason or "").rstrip(".")
    why = f": {reason}" if reason else ""
    return f"Rejected by {owner.name}, the owner{why}. Send again with a new receipt."


def _note(vista: models.Vista, month: date, items: list[models.VistaItem]) -> str:
    goals = [i.name for i in items if i.kind == "goal"]
    what = f"{vista.name} bills" if len(goals) < len(items) or not goals else ", ".join(goals)
    return f"Your {calendar.month_name[month.month]} share · {what}"


def plotted(db: Session, user_id: int) -> list[Plotted]:
    """Every share on one of the user's payouts, sent or still owed."""
    months = _Months(db)
    vistas: dict[int, models.Vista] = {}
    out = []
    for row in _transfers(db, user_id):
        if row.payout_id is None or row.from_channel_id is None:
            continue
        vista = vistas.get(row.vista_id) or db.get_one(models.Vista, row.vista_id)
        vistas[row.vista_id] = vista
        sent = _is_sent(row)
        if sent:
            amount = cents(row.amount)
            all_items = {
                i.id: i
                for i in db.scalars(
                    select(models.VistaItem).where(
                        models.VistaItem.id.in_([t.item_id for t in row.items])
                    )
                )
            }
            covered = list(all_items.values())
        else:
            table, standings, items = months.get(row.vista_id, row.month)
            standing = standings.get(row.member_id, shares.Standing())
            amount = standing.left(row.account_id)
            covered = [items[i] for i in table.get(row.member_id, {}).get(row.account_id, {})]
        if not amount:
            continue
        out.append(
            Plotted(
                id=row.id,
                payout_id=row.payout_id,
                channel_id=row.from_channel_id,
                amount=money(amount),
                sent=sent,
                month=row.month,
                vista=vista,
                account=row.account,
                note=_note(vista, row.month, covered),
                member=row.member.left_on is None,
                rejected=_rejection(db, row),
                receipts=[(r.id, r.filename) for r in row.receipts],
            )
        )
    return out


def _open_row(
    rows: list[models.VistaTransfer], member_id: int, account_id: int, month: date
) -> models.VistaTransfer | None:
    """The not-yet-sent transfer for one account and month, if there is one."""
    return next(
        (
            r
            for r in rows
            if (r.member_id, r.account_id, r.month) == (member_id, account_id, month)
            and not _is_sent(r)
        ),
        None,
    )


def _unplotted(
    db: Session, member: models.VistaMember, month: date, months: _Months
) -> tuple[dict[int, int], date | None]:
    """What a member still has to put on a payout, by account, and the first
    day any of it is due."""
    table, standings, items = months.get(member.vista_id, month)
    standing = standings.get(member.id)
    if standing is None:
        return {}, None
    rows = _transfers(db, member.user_id)
    left: dict[int, int] = {}
    due: list[date] = []
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    for account_id in sorted(standing.owed):
        row = _open_row(rows, member.id, account_id, month)
        if not standing.left(account_id) or (row is not None and row.payout_id is not None):
            continue
        left[account_id] = standing.left(account_id)
        for item_id in table.get(member.id, {}).get(account_id, {}):
            item = items[item_id]
            due.append(records.due_date(item, month) if item.kind == "bill" else last)
    return left, min(due, default=None)


def _month_before(day: date) -> date:
    before = add_months(day.replace(day=1), -1)
    return before.replace(day=min(day.day, calendar.monthrange(before.year, before.month)[1]))


def offers(
    db: Session,
    user_id: int,
    payout: models.Payout,
    boards: list[models.Payout],
    today: date,
    symbol: str,
) -> list[dict]:
    """The "Add {Vista} to this payout" panels for one board."""
    memberships = core.memberships(db, user_id)
    if not memberships:
        return []
    arrived = [b.date for b in boards if b.date <= today]
    # A board whose next one has already arrived is over.
    oldest_open = max(arrived, default=today)
    if payout.date < oldest_open:
        return []
    months = _Months(db)
    out = []
    for member in memberships:
        month = shares.share_month(db, member.vista_id, today)
        left, due = _unplotted(db, member, month, months)
        if due is None:
            continue
        since = _month_before(due)
        in_window = since <= payout.date <= due
        # With no payout in time, the next one is the best there is.
        if not in_window and (
            any(since <= b.date <= due and b.date >= oldest_open for b in boards)
            or payout.date < today
        ):
            continue
        parts = [
            f"{symbol}{money(value):,.2f} to {records.account(db, member.vista_id, a).name}"
            for a, value in left.items()
        ]
        out.append(
            {
                "vista": member.vista,
                "month_name": calendar.month_name[month.month],
                "total": money(sum(left.values())),
                "parts": " · ".join(parts),
                "day": f"{calendar.month_abbr[payout.date.month]} {payout.date.day}",
            }
        )
    return out


def plot(db: Session, vista_id: int, user_id: int, payout_id: int, channel_id: int) -> None:
    member = core.membership(db, vista_id, user_id)
    crud._require_owned(db, models.Payout, payout_id, user_id, "Payout")
    crud._require_owned(db, models.Channel, channel_id, user_id, "Channel")
    month = shares.share_month(db, vista_id, crud.today_for(db, user_id))
    left, _ = _unplotted(db, member, month, _Months(db))
    rows = _transfers(db, user_id)
    for account_id in left:
        row = _open_row(rows, member.id, account_id, month)
        if row is None:
            row = models.VistaTransfer(
                vista_id=vista_id, member_id=member.id, account_id=account_id, month=month
            )
            db.add(row)
        row.payout_id = payout_id
        row.from_channel_id = channel_id
    db.commit()


def own(db: Session, user_id: int, transfer_id: int) -> tuple[models.VistaTransfer, int]:
    """The user's own plotted share, and the payout it's on."""
    row = db.get(models.VistaTransfer, transfer_id)
    if row is None or row.member.user_id != user_id or row.payout_id is None:
        raise crud.OwnershipError("Share not found.")
    return row, row.payout_id


def _send(db: Session, row: models.VistaTransfer, today: date) -> None:
    """Fix the amount at what is still owed, and record what it covers."""
    table = shares.table(db, row.vista_id, row.month)
    standing = shares.standings(db, row.vista_id, row.month).get(row.member_id)
    amount = standing.left(row.account_id) if standing is not None else 0
    if not amount:
        raise VistaError("There's nothing left to send for this share.")
    row.items.clear()
    row.amount = money(amount)
    row.sent_on = today
    row.rejected = False
    row.reject_reason = None
    left = amount
    for item_id, owed in table[row.member_id][row.account_id].items():
        covered = sum(
            cents(part.amount)
            for part in db.scalars(
                select(models.VistaTransferItem)
                .join(models.VistaTransfer)
                .where(
                    models.VistaTransferItem.item_id == item_id,
                    models.VistaTransfer.member_id == row.member_id,
                    models.VistaTransfer.month == row.month,
                    models.VistaTransfer.id != row.id,
                    models.VistaTransfer.sent_on.is_not(None),
                    models.VistaTransfer.rejected.is_(False),
                )
            )
        )
        take = max(0, min(left, owed - covered))
        if take:
            row.items.append(models.VistaTransferItem(item_id=item_id, amount=money(take)))
            left -= take


def set_sent(db: Session, user_id: int, transfer_id: int, sent: bool) -> int:
    """Tick a share off, or back. Returns its board."""
    row, payout_id = own(db, user_id, transfer_id)
    if row.member.left_on is not None:
        raise VistaError("You've left this Vista.")
    if sent and not _is_sent(row):
        _send(db, row, crud.today_for(db, user_id))
    elif not sent and _is_sent(row):
        # One unsent transfer per account and month, or the share counts twice.
        spare = _open_row(_transfers(db, user_id), row.member_id, row.account_id, row.month)
        if spare is not None:
            db.delete(spare)
        row.items.clear()
        row.amount = None
        row.sent_on = None
    db.commit()
    return payout_id


def unplot(db: Session, user_id: int, transfer_id: int) -> int:
    """Take a Vista off a payout: every share of it on that board, so one that
    was marked sent is no longer. Returns the board."""
    row, payout_id = own(db, user_id, transfer_id)
    left = row.member.left_on is not None
    for other in _transfers(db, user_id):
        if (other.member_id, other.payout_id) != (row.member_id, payout_id):
            continue
        if left and _is_sent(other):
            # What they sent stays in the Vista's records.
            other.payout_id = None
            other.from_channel_id = None
        else:
            db.delete(other)
    db.commit()
    return payout_id


def send_step(db: Session, user_id: int, payout_id: int, channel_id: int) -> None:
    """ "Mark all sent" for the shares one account sends. Doesn't commit."""
    today = crud.today_for(db, user_id)
    for row in _transfers(db, user_id):
        if (
            (row.payout_id, row.from_channel_id) == (payout_id, channel_id)
            and not _is_sent(row)
            and row.member.left_on is None
        ):
            standing = shares.standings(db, row.vista_id, row.month).get(row.member_id)
            if standing is not None and standing.left(row.account_id):
                _send(db, row, today)
                db.flush()


def payout_date(db: Session, member: models.VistaMember, month: date) -> date | None:
    """The member's own payout that their unsent share is on."""
    for row in _transfers(db, member.user_id):
        if (
            row.member_id == member.id
            and row.month == month
            and row.payout_id is not None
            and not _is_sent(row)
        ):
            payout = db.get(models.Payout, row.payout_id)
            if payout is not None:
                return payout.date
    return None
