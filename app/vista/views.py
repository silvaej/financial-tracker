"""The template context of each Vista page."""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, models
from app.vista import core, shares
from app.vista.core import add_months, cents, money

Context = dict[str, Any]


def base(db: Session, member: models.VistaMember) -> Context:
    today = crud.today_for(db, member.user_id)
    month = shares.share_month(db, member.vista_id, today)
    here = core.members(db, member.vista_id)
    return {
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


def overview_page(db: Session, member: models.VistaMember) -> Context:
    return base(db, member)
