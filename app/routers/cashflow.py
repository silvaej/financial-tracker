from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.templating import templates

router = APIRouter(prefix="/cashflow", tags=["cashflow"])


def _render_page(
    request: Request, db: Session, user_id: int, year: int | None = None, month: int | None = None
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/cashflow_page.html", crud.cashflow_page_data(db, user_id, year, month)
    )


def _year_month_for(db: Session, cash_flow_month_id: int) -> tuple[int | None, int | None]:
    """Resolves which (year, month) a save/placement/transfer action just
    touched, so the page re-renders showing that same month afterward
    rather than snapping back to whatever month cashflow_page_data would
    default to."""
    cash_flow_month = db.get(models.CashFlowMonth, cash_flow_month_id)
    if cash_flow_month is None:
        return None, None
    return cash_flow_month.year, cash_flow_month.month


@router.get("")
def index(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    template = (
        "partials/cashflow_page.html" if request.headers.get("HX-Request") else "cashflow.html"
    )
    return templates.TemplateResponse(
        request, template, crud.cashflow_page_data(db, current_user.id, year, month)
    )


@router.post("/nudge/dismiss")
def dismiss_nudge(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.dismiss_nudge(db, current_user.id, "cashflow")
    return _render_page(request, db, current_user.id)


@router.post("/{cash_flow_month_id}/save")
def save_canvas(
    request: Request,
    cash_flow_month_id: int,
    data: schemas.CanvasSaveIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        error = crud.save_canvas(db, cash_flow_month_id, data, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if error is not None:
        raise HTTPException(status_code=422, detail=error)
    year, month = _year_month_for(db, cash_flow_month_id)
    return _render_page(request, db, current_user.id, year, month)


@router.post("/{cash_flow_month_id}/preview")
def preview_canvas(
    cash_flow_month_id: int,
    data: schemas.CanvasSaveIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> schemas.CanvasPreviewOut:
    try:
        return crud.preview_canvas(db, cash_flow_month_id, data, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
