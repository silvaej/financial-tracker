from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.templating import templates

router = APIRouter(prefix="/goals", tags=["goals"])


def _render_page(request: Request, db: Session, user_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/goals_page.html", crud.goals_page_data(db, user_id)
    )


def _parse_channel_id(raw: str) -> int | None:
    return int(raw) if raw else None


def _parse_allocated(raw: str) -> float:
    return float(raw) if raw else 0.0


@router.get("")
def index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    template = "partials/goals_page.html" if request.headers.get("HX-Request") else "goals.html"
    return templates.TemplateResponse(request, template, crud.goals_page_data(db, current_user.id))


@router.post("")
def create_goal(
    request: Request,
    name: str = Form(...),
    target: float = Form(...),
    months: int = Form(1),
    channel_id: str = Form(""),
    allocated: str = Form(""),
    round_up_to_hundred: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.create_goal(
            db,
            schemas.GoalCreate(
                name=name,
                target=target,
                months=months,
                channel_id=_parse_channel_id(channel_id),
                allocated=_parse_allocated(allocated),
                round_up_to_hundred=round_up_to_hundred,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/{goal_id}")
def update_goal(
    request: Request,
    goal_id: int,
    name: str = Form(...),
    target: float = Form(...),
    months: int = Form(...),
    channel_id: str = Form(""),
    allocated: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.update_goal(
            db,
            goal_id,
            schemas.GoalUpdate(
                name=name,
                target=target,
                months=months,
                channel_id=_parse_channel_id(channel_id),
                allocated=_parse_allocated(allocated),
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/{goal_id}/round-up")
def set_goal_round_up(
    request: Request,
    goal_id: int,
    round_up_to_hundred: bool = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.set_goal_round_up(db, goal_id, round_up_to_hundred, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


def _render_cashflow(request: Request, db: Session, user_id: int, payout_id: int) -> HTMLResponse:
    """Re-renders Cash Flow for the month of the board that was just touched."""
    year, month = crud.payout_year_month(db, payout_id, user_id)
    return templates.TemplateResponse(
        request,
        "partials/cashflow_page.html",
        crud.cashflow_page_data(db, user_id, year, month),
    )


@router.post("/{goal_id}/placement")
def create_goal_placement(
    request: Request,
    goal_id: int,
    payout_id: int = Form(...),
    x: float = Form(...),
    y: float = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.place_goal(db, payout_id, goal_id, x, y, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_cashflow(request, db, current_user.id, payout_id)


@router.patch("/{goal_id}/placement")
def update_goal_placement(
    goal_id: int,
    data: schemas.PlacementUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    try:
        crud.place_goal(db, data.payout_id, goal_id, data.x, data.y, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=204)


@router.delete("/{goal_id}/placement")
def delete_goal_placement(
    request: Request,
    goal_id: int,
    payout_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.remove_goal_placement(db, payout_id, goal_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_cashflow(request, db, current_user.id, payout_id)


@router.delete("/{goal_id}")
def delete_goal(
    request: Request,
    goal_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.delete_goal(db, goal_id, current_user.id)
    return _render_page(request, db, current_user.id)


@router.post("/nudge/dismiss")
def dismiss_nudge(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.dismiss_nudge(db, current_user.id, "goals")
    return _render_page(request, db, current_user.id)
