"""The template context of each Vista page."""

import calendar
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, models
from app.vista import core, plot, receipts, records, shares
from app.vista.core import add_months, cents, money

Context = dict[str, Any]


def base(db: Session, member: models.VistaMember) -> Context:
    today = crud.today_for(db, member.user_id)
    month = shares.share_month(db, member.vista_id, today)
    here = core.members(db, member.vista_id)
    ctx = {
        "vista": member.vista,
        "me": member,
        "members": here,
        # "You" for your own rows, the person's name for everyone else's.
        "names": {
            m.id: "You" if m.id == member.id else m.name
            for m in core.all_members(db, member.vista_id)
        },
        "today": today,
        "month": month,
        "month_name": month.strftime("%B"),
    }
    ctx["checks"] = _checks(db, ctx)
    return ctx


def _join_names(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def split_label(split: models.VistaSplit | None) -> str:
    return core.SPLIT_KINDS.get(split.kind if split else "equal", "Equal")


def _split_line(split: models.VistaSplit, ctx: Context) -> str:
    """ "Efren 40% · Jamie 35% · you 25%", for a change being offered."""
    me = ctx["me"]
    listed = {s.member_id: s for s in split.shares}
    parts = []
    for member in sorted(ctx["members"], key=lambda m: (m.id == me.id, m.id)):
        share = listed.get(member.id)
        if share is None:
            continue
        name = "you" if member.id == me.id else member.name
        if split.kind == "percent":
            parts.append(f"{name} {float(share.value):g}%")
        elif split.kind == "fixed":
            symbol = crud.CURRENCY_SYMBOLS[ctx["vista"].currency_code]
            parts.append(f"{name} {symbol}{float(share.value):,.2f}")
    return " · ".join(parts)


def _offers(db: Session, ctx: Context) -> list[Context]:
    """Pending changes as this member sees them."""
    me = ctx["me"]
    vista_id = me.vista_id
    items = {
        i.id: i
        for i in db.scalars(select(models.VistaItem).where(models.VistaItem.vista_id == vista_id))
    }
    out = []
    for split in shares.pending_splits(db, vista_id):
        mine = next((s for s in split.shares if s.member_id == me.id), None)
        starts: date = max(split.starts, add_months(ctx["month"], 1))
        now = shares.total_of(shares.table(db, vista_id, ctx["month"]), me.id)
        then = shares.total_of(shares.table(db, vista_id, starts, proposed=split), me.id)
        waiting = [
            s.member_id
            for s in split.shares
            if not s.accepted and any(m.id == s.member_id for m in ctx["members"])
        ]
        item = items.get(split.item_id) if split.item_id else None
        out.append(
            {
                "split": split,
                "item": item,
                "mine": mine,
                "asked_by_me": split.proposed_by == me.id,
                "proposer": ctx["names"][split.proposed_by],
                "now": money(now),
                "then": money(then),
                "starts_name": starts.strftime("%B"),
                "label": "Vista default" if split.kind == "default" else split_label(split),
                "line": _split_line(split, ctx),
                "waiting_on": _join_names([ctx["names"][m] for m in waiting]),
                "new_shares": {
                    m.id: money(
                        shares.total_of(shares.table(db, vista_id, starts, proposed=split), m.id)
                    )
                    for m in ctx["members"]
                },
            }
        )
    return out


def members_page(db: Session, member: models.VistaMember) -> Context:
    ctx = base(db, member)
    vista_id, month = member.vista_id, ctx["month"]
    standings = shares.standings(db, vista_id, month)
    accounts = list(
        db.scalars(
            select(models.VistaAccount)
            .where(models.VistaAccount.vista_id == vista_id)
            .order_by(models.VistaAccount.id)
        )
    )
    default = shares.default_split(db, vista_id, add_months(month, 1))
    values = {s.member_id: float(s.value) for s in default.shares} if default else {}
    next_month = add_months(month, 1)
    next_table = shares.table(db, vista_id, next_month)
    this_table = shares.table(db, vista_id, month)

    rows = []
    for other in ctx["members"]:
        standing = standings.get(other.id, shares.Standing())
        unsent = [
            f"{a.name} {money(standing.left(a.id)):,.2f}" for a in accounts if standing.left(a.id)
        ]
        changed = shares.total_of(next_table, other.id)
        rows.append(
            {
                "member": other,
                "holds": [a.name for a in accounts if a.holder_id == other.id],
                "owed": money(standing.total),
                "sent": money(standing.paid),
                "pct": min(100, round(standing.paid * 100 / standing.total))
                if standing.total
                else 0,
                "status": standing.status,
                "unsent": unsent if standing.status == "Partly sent" else [],
                "from_next": money(changed)
                if default is not None
                and default.starts == next_month
                and changed != shares.total_of(this_table, other.id)
                else None,
            }
        )

    total = sum(s.total for s in standings.values())
    sent = sum(s.paid for s in standings.values())
    offers = _offers(db, ctx)
    default_offer = next((o for o in offers if o["split"].item_id is None), None)
    monthly = sum(
        cents(i.amount) for i in shares.items(db, vista_id, month) if i.account_id is not None
    )
    return ctx | {
        "rows": rows,
        "total": money(total),
        "sent": money(sent),
        "unsent": money(max(0, total - sent)),
        "next_month_name": next_month.strftime("%B"),
        "default_kind": default.kind if default else "equal",
        "default_values": values,
        "monthly": money(monthly),
        "offers": [o for o in offers if o["mine"] is not None and not o["asked_by_me"]],
        "default_offer": default_offer,
        "kinds": core.SPLIT_KINDS,
    }


def _item_statuses(db: Session, item_id: int, month: date) -> dict[int, str]:
    """Whether each member's part of one bill or goal has been sent. Members
    who aren't listed haven't."""
    rows = db.execute(
        select(models.VistaTransfer.member_id, models.VistaTransfer.rejected)
        .join(models.VistaTransferItem)
        .where(
            models.VistaTransfer.month == month,
            models.VistaTransferItem.item_id == item_id,
            models.VistaTransfer.sent_on.is_not(None),
        )
    )
    out: dict[int, str] = {}
    for member_id, rejected in rows:
        if out.get(member_id) != "Sent":
            out[member_id] = "Rejected" if rejected else "Sent"
    return out


def _checks(db: Session, ctx: Context) -> list[Context]:
    """The receipts the owner can open, newest share last."""
    if not ctx["me"].is_owner:
        return []
    return [
        {
            "id": t.id,
            "member_id": t.member_id,
            "account_id": t.account_id,
            "month": t.month,
            "name": ctx["names"][t.member_id],
            "account": t.account.name,
            "amount": money(cents(t.amount)),
            "marked": f"{t.sent_on:%a, %b} {t.sent_on.day}" if t.sent_on else "",
            "files": [(r.id, r.filename, r.mimetype == "application/pdf") for r in t.receipts],
            "rejected": t.rejected,
            "reason": t.reject_reason,
        }
        for t in receipts.checks(db, ctx["vista"].id)
    ]


def _split_of(db: Session, ctx: Context, item: models.VistaItem, month: date) -> Context:
    """How one bill or goal is divided in a month, member by member."""
    vista_id = item.vista_id
    own = shares.item_split(db, vista_id, item.id, month)
    rule = own or shares.default_split(db, vista_id, month)
    table = shares.table(db, vista_id, month)
    statuses = _item_statuses(db, item.id, month)
    rows = []
    for other in ctx["members"]:
        value = table.get(other.id, {}).get(item.account_id, {}).get(item.id, 0)
        rows.append(
            {
                "member": other,
                "amount": money(value),
                "pct": round(value * 1000 / cents(item.amount)) / 10 if item.amount else 0,
                "status": statuses.get(other.id, "Not sent"),
                "checks": [
                    c
                    for c in ctx["checks"]
                    if (c["member_id"], c["account_id"], c["month"])
                    == (other.id, item.account_id, month)
                ],
            }
        )
    kind = rule.kind if rule else "equal"
    if kind == "per_bill":
        kind = "equal"
    pending = next((s for s in shares.pending_splits(db, vista_id) if s.item_id == item.id), None)
    values = {s.member_id: float(s.value) for s in own.shares} if own else {}
    paying = sum(1 for r in rows if r["amount"])
    label = core.SPLIT_KINDS[kind]
    return {
        "kind": own.kind if own else "default",
        "values": values,
        "rows": rows,
        "label": f"Equal · {paying} ways" if kind == "equal" else label,
        "short_label": label,
        "pending": pending,
    }


def _split_options(db: Session, ctx: Context) -> list[tuple[str, str]]:
    """What a bill's or goal's Split select offers."""
    base_split = shares.default_split(db, ctx["vista"].id, add_months(ctx["month"], 1))
    own = [("percent", "Percentages"), ("fixed", "Fixed amounts")]
    if base_split is None or base_split.kind in ("equal", "per_bill"):
        return [("default", "Equal"), *own]
    return [("default", "Vista default"), ("equal", "Equal"), *own]


def _bill_rows(db: Session, ctx: Context) -> list[Context]:
    rows = []
    for item, month in records.bills(db, ctx["vista"].id, ctx["today"]):
        amount = cents(item.amount)
        free = records.free(db, item.account)
        paid = records.payment(db, item.id, month) is not None
        rows.append(
            {
                "item": item,
                "month": month,
                "due": records.due_date(item, month),
                "paid": paid,
                "short": money(amount - free) if not paid and free < amount else 0,
                "split": _split_of(db, ctx, item, month),
            }
        )
    return rows


def _account_rows(db: Session, ctx: Context) -> list[Context]:
    me = ctx["me"]
    out = []
    for account in records.accounts(db, me.vista_id):
        holder = account.holder
        if holder is None:
            held = "Held jointly"
            qr_caption = "Joint account QR code"
        elif holder.id == me.id:
            held, qr_caption = "Held by you", "Your QR code"
        else:
            held, qr_caption = f"Held by {holder.name}", f"{holder.name}’s QR code"
        out.append(
            {
                "account": account,
                "balance": money(records.balance(db, account)),
                "held": held,
                "qr_caption": qr_caption,
            }
        )
    return out


def bills_page(db: Session, member: models.VistaMember) -> Context:
    ctx = base(db, member)
    rows = _bill_rows(db, ctx)
    return ctx | {
        "bills": rows,
        "monthly": money(sum(cents(r["item"].amount) for r in rows)),
        "accounts": records.accounts(db, member.vista_id),
        "split_options": _split_options(db, ctx),
    }


def _activity(db: Session, ctx: Context, account: models.VistaAccount) -> list[Context]:
    """This month's money in and out of an account, newest first."""
    start: date = ctx["today"].replace(day=1)
    end = add_months(start, 1)
    out: list[Context] = []
    transfers = db.scalars(
        select(models.VistaTransfer).where(
            models.VistaTransfer.account_id == account.id,
            models.VistaTransfer.sent_on >= start,
            models.VistaTransfer.sent_on < end,
            models.VistaTransfer.rejected.is_(False),
        )
    )
    for t in transfers:
        name = ctx["names"][t.member_id]
        out.append(
            {
                "text": f"{name} sent {t.month:%B}’s share",
                "on": t.sent_on,
                "amount": float(t.amount or 0),
            }
        )
    payments = db.execute(
        select(models.VistaBillPayment, models.VistaItem.name)
        .join(models.VistaItem, models.VistaItem.id == models.VistaBillPayment.item_id)
        .where(
            models.VistaBillPayment.account_id == account.id,
            models.VistaBillPayment.paid_on >= start,
            models.VistaBillPayment.paid_on < end,
        )
    )
    for paid, name in payments:
        out.append({"text": f"{name} paid", "on": paid.paid_on, "amount": -float(paid.amount)})
    corrections = db.scalars(
        select(models.VistaCorrection).where(
            models.VistaCorrection.account_id == account.id,
            models.VistaCorrection.made_on >= start,
            models.VistaCorrection.made_on < end,
        )
    )
    for c in corrections:
        out.append({"text": "Balance corrected", "on": c.made_on, "amount": float(c.amount)})
    return sorted(out, key=lambda row: row["on"], reverse=True)


def accounts_page(db: Session, member: models.VistaMember, selected: int | None = None) -> Context:
    ctx = base(db, member)
    rows = _account_rows(db, ctx)
    context = ctx | {
        "accounts": rows,
        "total": money(sum(cents(r["balance"]) for r in rows)),
        "types": records.ACCOUNT_TYPES,
        "selected": None,
    }
    row = next((r for r in rows if r["account"].id == selected), None)
    if row is None:
        return context
    account = row["account"]
    made_of = records.parts(db, account)
    month = ctx["month"]
    standings = shares.standings(db, member.vista_id, month)
    owing = [
        "Your share" if m.id == member.id else f"{m.name}’s"
        for m in sorted(ctx["members"], key=lambda m: (m.id != member.id, m.id))
        if (s := standings.get(m.id)) is not None and s.left(account.id)
    ]
    return context | {
        "selected": row,
        "parts": {key: money(value) for key, value in made_of.items()},
        "activity": _activity(db, ctx, account),
        "activity_month": ctx["today"].strftime("%B"),
        "owing": f"{_join_names(owing)} {'is' if len(owing) == 1 else 'are'} not sent yet"
        if owing
        else "",
    }


def _sent_line(senders: list[str], month_name: str) -> str:
    if not senders:
        return ""
    verb = "have" if len(senders) > 1 or senders == ["You"] else "has"
    return f"{_join_names(senders)} {verb} sent {month_name}’s"


def _goal_cards(db: Session, ctx: Context) -> list[Context]:
    vista_id, month, me = ctx["vista"].id, ctx["month"], ctx["me"]
    out = []
    for item in shares.items(db, vista_id, month, "goal"):
        saved = shares.saved(db, item.id)
        target, monthly = cents(item.target), cents(item.amount)
        left = max(0, target - saved)
        split = _split_of(db, ctx, item, month)
        parts = [r["amount"] for r in split["rows"] if r["amount"]]
        mine = next((r["amount"] for r in split["rows"] if r["member"].id == me.id), 0)
        people = []
        for row in split["rows"]:
            people.append(
                {
                    "member": row["member"],
                    "status": row["status"],
                    "put_in": money(shares.saved(db, item.id, member_id=row["member"].id)),
                    "checks": row["checks"],
                }
            )
        sent = [ctx["names"][p["member"].id] for p in people if p["status"] == "Sent"]
        done = add_months(month, -(-left // monthly) - 1) if left and monthly else None
        out.append(
            {
                "item": item,
                "saved": money(saved),
                "pct": min(100, round(saved * 100 / target)) if target else 0,
                # Centavos left over make equal parts differ by one.
                "each": min(parts)
                if parts and cents(max(parts)) - cents(min(parts)) <= 1
                else None,
                "mine": mine,
                "eta": done.strftime("%B %Y") if done else None,
                "people": people,
                "sent_line": _sent_line(sent, ctx["month_name"]),
                "split": split,
            }
        )
    return out


def goals_page(db: Session, member: models.VistaMember) -> Context:
    ctx = base(db, member)
    return ctx | {
        "goals": _goal_cards(db, ctx),
        "accounts": records.accounts(db, member.vista_id),
        "split_options": [
            (value, "Split equally" if label == "Equal" else label)
            for value, label in _split_options(db, ctx)
        ],
    }


def overview_page(db: Session, member: models.VistaMember) -> Context:
    ctx = base(db, member)
    vista_id, month = member.vista_id, ctx["month"]
    standings = shares.standings(db, vista_id, month)
    accounts = records.accounts(db, vista_id)
    bills = _bill_rows(db, ctx)
    goals = _goal_cards(db, ctx)
    bill_accounts = {r["item"].account_id: r["item"].account for r in bills}
    main = bills[0]["item"].account if bills else (accounts[0] if accounts else None)
    short = next((r for r in bills if r["short"]), None)
    default = shares.default_split(db, vista_id, month)
    mine = standings.get(member.id, shares.Standing())
    rows = []
    for other in ctx["members"]:
        standing = standings.get(other.id, shares.Standing())
        held = [a.name for a in accounts if a.holder_id == other.id]
        role = "Owner" if other.is_owner else f"Holds {held[0]}" if held else "Member"
        rows.append(
            {
                "member": other,
                "role": role,
                "owed": money(standing.total),
                "status": standing.status,
            }
        )
    waiting = 0
    if short is not None:
        account_id = short["item"].account_id
        waiting = sum(
            1 for s in shares.standings(db, vista_id, short["month"]).values() if s.left(account_id)
        )
    on = plot.payout_date(db, member, month)
    return ctx | {
        "my_payout": f"{calendar.month_abbr[on.month]} {on.day}" if on else None,
        "rows": rows,
        "bills": bills[:5],
        "short": short,
        "waiting": waiting,
        "total": money(sum(s.total for s in standings.values())),
        "sent": money(sum(s.paid for s in standings.values())),
        "sent_count": sum(1 for s in standings.values() if s.paid and not s.outstanding),
        "covers": " and ".join(
            word
            for word, there in (("Bills", bills), ("goals" if len(goals) > 1 else "goal", goals))
            if there
        ),
        "mine": money(mine.total),
        "mine_status": mine.status,
        "main_account": main,
        "main_balance": money(records.balance(db, main)) if main else 0,
        "bills_from": next(iter(bill_accounts.values())).name
        if len(bill_accounts) == 1
        else "shared accounts",
        "split_name": split_label(default),
        "goals": goals,
    }
