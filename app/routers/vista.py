from collections.abc import Callable

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app import crud, models
from app.auth import get_current_user
from app.database import get_db
from app.forms import parse_optional_id
from app.templating import templates
from app.vista import core, shares, views

router = APIRouter(prefix="/vista", tags=["vista"])

SECTIONS: dict[str, Callable[[Session, models.VistaMember], views.Context]] = {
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


def render(request: Request, db: Session, member: models.VistaMember, section: str) -> HTMLResponse:
    request.state.space = member
    context = SECTIONS[section](db, member) | {"section": section}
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


@router.get("/{vista_id}")
def overview(member: models.VistaMember = Depends(current_member)) -> Response:
    return RedirectResponse(url=f"/vista/{member.vista_id}/members", status_code=303)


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
async def propose_split(
    request: Request,
    db: Session = Depends(get_db),
    member: models.VistaMember = Depends(current_member),
) -> HTMLResponse:
    form = await request.form()
    kind = str(form.get("kind", ""))
    item_id = parse_optional_id(str(form.get("item_id", "")))
    values: dict[int, float] = {}
    for other in core.members(db, member.vista_id):
        raw = str(form.get(f"{kind}_{other.id}", "")).replace(",", "").strip()
        try:
            values[other.id] = float(raw or 0)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter a number.") from exc

    def change() -> None:
        core.require_owner(member, "change how things are split")
        shares.propose(db, member, item_id, kind, values)
        db.commit()

    return act(request, db, member, "members", change)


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
