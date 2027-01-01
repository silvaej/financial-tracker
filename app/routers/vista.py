from collections.abc import Callable
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app import crud, models
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm, parse_optional_id
from app.image_uploads import read_image_upload
from app.routers.channels import MAX_QR_BYTES
from app.templating import templates
from app.vista import core, receipts, records, shares, views

router = APIRouter(prefix="/vista", tags=["vista"])

SECTIONS: dict[str, Callable[[Session, models.VistaMember], views.Context]] = {
    "overview": views.overview_page,
    "bills": views.bills_page,
    "goals": views.goals_page,
    "accounts": views.accounts_page,
    "members": views.members_page,
}


def current_member(
    request: Request,
    vista_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> models.VistaMember:
    try:
        member = core.membership(db, vista_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # base.html draws the Vista's menu in place of the personal one.
    request.state.space = member
    return member


def render(
    request: Request,
    db: Session,
    member: models.VistaMember,
    section: str,
    context: views.Context | None = None,
) -> HTMLResponse:
    request.state.space = member
    context = (context or SECTIONS[section](db, member)) | {"section": section}
    partial = request.headers.get("HX-Request") and not request.headers.get(
        "HX-History-Restore-Request"
    )
    name = f"vista/{section}_page.html" if partial else "vista/shell.html"
    return templates.TemplateResponse(request, name, context)


def act(
    request: Request,
    db: Session,
    member: models.VistaMember,
    section: str,
    action: Callable[[], object],
) -> HTMLResponse:
    """Run a change and draw the page it was made on again."""
    try:
        action()
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return render(request, db, member, section)


def _go(request: Request, url: str) -> Response:
    """A move to another space, which needs the whole page: its menu differs."""
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


@router.post("")
def create(
    request: Request,
    name: str = Form(""),
    split: str = Form("equal"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        vista = core.create_vista(db, current_user, name, split)
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "vista/ready.html", {"vista": vista})


@router.get("/join/{token}")
def join_page(
    request: Request,
    token: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    vista = core.vista_for_token(db, token)
    context: views.Context = {"vista": vista, "token": token}
    if vista is not None:
        mine = core.memberships(db, current_user.id)
        if any(m.vista_id == vista.id for m in mine):
            return RedirectResponse(url=f"/vista/{vista.id}", status_code=303)
        here = core.members(db, vista.id)
        context |= {
            "owner": next((m.name for m in here if m.is_owner), ""),
            "count": len(here),
            "full": len(mine) >= core.MAX_VISTAS,
            "wrong_currency": current_user.currency_code != vista.currency_code,
        }
    return templates.TemplateResponse(
        request, "vista/join.html", context, status_code=200 if vista else 404
    )


@router.post("/join/{token}")
def join(
    request: Request,
    token: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    try:
        vista = core.join(db, current_user, token)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _go(request, f"/vista/{vista.id}")


async def split_values(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> dict[str, dict[int, float]]:
    """The percentages and fixed amounts a split form sends, by kind."""
    form = await request.form()
    out: dict[str, dict[int, float]] = {"percent": {}, "fixed": {}}
    for other in core.members(db, member.vista_id):
        for kind, values in out.items():
            raw = str(form.get(f"{kind}_{other.id}", "")).replace(",", "").strip()
            try:
                values[other.id] = float(raw or 0)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="Enter a number.") from exc
    return out


async def qr_upload(qr: UploadFile | None = File(None)) -> tuple[bytes, str] | None:
    return await read_image_upload(qr, max_bytes=MAX_QR_BYTES, label="QR code")


@router.get("/{vista_id}")
def overview(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return render(request, db, member, "overview")


@router.get("/{vista_id}/bills")
def bills(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return render(request, db, member, "bills")


@router.post("/{vista_id}/bills")
@router.patch("/{vista_id}/bills/{item_id}")
def save_bill(
    request: Request,
    item_id: int | None = None,
    name: str = Form(""),
    due_day: int = Form(...),
    account_id: str = Form(""),
    amount: MoneyForm = REQUIRED,
    split: str = Form("default"),
    values: dict[str, dict[int, float]] = Depends(split_values),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request,
        db,
        member,
        "bills",
        lambda: records.save_bill(
            db,
            member,
            item_id,
            name=name,
            due_day=due_day,
            account_id=parse_optional_id(account_id),
            amount=amount,
            split=split,
            values=values.get(split, {}),
        ),
    )


@router.delete("/{vista_id}/bills/{item_id}")
def remove_bill(
    request: Request,
    item_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request, db, member, "bills", lambda: records.remove_item(db, member, item_id, "bill")
    )


@router.post("/{vista_id}/bills/{item_id}/paid")
def mark_paid(
    request: Request,
    item_id: int,
    month: date = Form(...),
    paid: bool = Form(True),
    section: str = Form("bills"),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request,
        db,
        member,
        "overview" if section == "overview" else "bills",
        lambda: records.set_paid(db, member, item_id, month, paid),
    )


@router.get("/{vista_id}/goals")
def goals(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return render(request, db, member, "goals")


@router.post("/{vista_id}/goals")
@router.patch("/{vista_id}/goals/{item_id}")
def save_goal(
    request: Request,
    item_id: int | None = None,
    name: str = Form(""),
    target: MoneyForm = REQUIRED,
    monthly: MoneyForm = REQUIRED,
    account_id: str = Form(""),
    split: str = Form("default"),
    values: dict[str, dict[int, float]] = Depends(split_values),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request,
        db,
        member,
        "goals",
        lambda: records.save_goal(
            db,
            member,
            item_id,
            name=name,
            target=target,
            monthly=monthly,
            account_id=parse_optional_id(account_id),
            split=split,
            values=values.get(split, {}),
        ),
    )


@router.delete("/{vista_id}/goals/{item_id}")
def remove_goal(
    request: Request,
    item_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request, db, member, "goals", lambda: records.remove_item(db, member, item_id, "goal")
    )


@router.get("/{vista_id}/accounts")
def accounts(
    request: Request,
    account: int | None = None,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return render(request, db, member, "accounts", views.accounts_page(db, member, account))


@router.post("/{vista_id}/accounts")
@router.post("/{vista_id}/accounts/{account_id}")
def save_account(
    request: Request,
    account_id: int | None = None,
    name: str = Form(""),
    account_type: str = Form("Bank"),
    holder_id: str = Form(""),
    balance: MoneyForm = 0,
    image: tuple[bytes, str] | None = Depends(qr_upload),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    try:
        row = records.save_account(
            db,
            member,
            account_id,
            name=name,
            account_type=account_type,
            holder_id=parse_optional_id(holder_id),
            start_amount=balance,
            qr=image,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    selected = row.id if account_id is not None else None
    return render(request, db, member, "accounts", views.accounts_page(db, member, selected))


@router.post("/{vista_id}/accounts/{account_id}/correct")
def correct_balance(
    request: Request,
    account_id: int,
    balance: MoneyForm = REQUIRED,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    try:
        records.correct(db, member, account_id, balance)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return render(request, db, member, "accounts", views.accounts_page(db, member, account_id))


@router.get("/{vista_id}/accounts/{account_id}/qr")
def account_qr(
    account_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> Response:
    try:
        row = records.account(db, member.vista_id, account_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if row.qr_data is None:
        raise HTTPException(status_code=404)
    return Response(content=row.qr_data, media_type=row.qr_mimetype)


@router.get("/{vista_id}/members")
def members(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return render(request, db, member, "members")


@router.post("/{vista_id}/leave")
def leave(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    name, user_id = member.vista.name, member.user_id
    assert user_id is not None
    core.leave(db, member.vista_id, user_id)
    return templates.TemplateResponse(request, "vista/left.html", {"name": name})


@router.post("/{vista_id}/delete")
def delete(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> Response:
    try:
        core.delete_vista(db, member.vista_id, member.user_id or 0)
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _go(request, "/")


@router.delete("/{vista_id}/members/{member_id}")
def remove_member(
    request: Request,
    member_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request,
        db,
        member,
        "members",
        lambda: core.remove_member(db, member.vista_id, member.user_id or 0, member_id),
    )


@router.post("/{vista_id}/members/{member_id}/owner")
def make_owner(
    request: Request,
    member_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    return act(
        request,
        db,
        member,
        "members",
        lambda: core.make_owner(db, member.vista_id, member.user_id or 0, member_id),
    )


@router.post("/{vista_id}/split")
def propose_split(
    request: Request,
    kind: str = Form(""),
    values: dict[str, dict[int, float]] = Depends(split_values),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    def change() -> None:
        core.require_owner(member, "change how things are split")
        shares.propose(db, member, None, kind, values.get(kind, {}))
        db.commit()

    return act(request, db, member, "members", change)


@router.get("/{vista_id}/receipts/{receipt_id}")
def view_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> Response:
    """For the sender and the owner only."""
    try:
        receipt = receipts.view(db, member.vista_id, member.user_id or 0, receipt_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=receipt.data, media_type=receipt.mimetype)


def _decide(
    request: Request,
    db: Session,
    member: models.VistaMember,
    transfer_id: int,
    action: Callable[[], object],
) -> HTMLResponse:
    """Reject or restore a share, then draw the Bills or Goals page it was
    asked from with the receipt still open."""
    try:
        action()
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except core.VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    on_goals = "/goals" in request.headers.get("HX-Current-URL", "")
    section = "goals" if on_goals else "bills"
    context = SECTIONS[section](db, member) | {"open_check": transfer_id}
    return render(request, db, member, section, context)


@router.post("/{vista_id}/transfers/{transfer_id}/reject")
def reject_share(
    request: Request,
    transfer_id: int,
    reason: str = Form(""),
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    vista_id, user_id = member.vista_id, member.user_id or 0
    return _decide(
        request,
        db,
        member,
        transfer_id,
        lambda: receipts.reject(db, vista_id, user_id, transfer_id, reason),
    )


@router.delete("/{vista_id}/transfers/{transfer_id}/reject")
def undo_rejection(
    request: Request,
    transfer_id: int,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    vista_id, user_id = member.vista_id, member.user_id or 0
    return _decide(
        request,
        db,
        member,
        transfer_id,
        lambda: receipts.unreject(db, vista_id, user_id, transfer_id),
    )


@router.post("/{vista_id}/split/{split_id}/{reply}")
def answer_split(
    request: Request,
    split_id: int,
    reply: str,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    vista_id, user_id = member.vista_id, member.user_id or 0
    if reply == "cancel":
        action = lambda: shares.cancel(db, vista_id, user_id, split_id)  # noqa: E731
    elif reply in ("accept", "keep"):
        action = lambda: shares.answer(db, vista_id, user_id, split_id, reply == "accept")  # noqa: E731
    else:
        raise HTTPException(status_code=404)
    return act(request, db, member, "members", action)
