from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.templating import templates

router = APIRouter(prefix="/transfers", tags=["transfers"])


def _render_page(
    request: Request, db: Session, user_id: int, year: int | None = None, month: int | None = None
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/cashflow_page.html", crud.cashflow_page_data(db, user_id, year, month)
    )


@router.post("")
def create_transfer(
    request: Request,
    cash_flow_month_id: int = Form(...),
    from_channel_id: int = Form(...),
    to_channel_id: int = Form(...),
    amount: float = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.create_transfer(
            db,
            schemas.TransferCreate(
                cash_flow_month_id=cash_flow_month_id,
                from_channel_id=from_channel_id,
                to_channel_id=to_channel_id,
                amount=amount,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    cash_flow_month = db.get(models.CashFlowMonth, cash_flow_month_id)
    year = cash_flow_month.year if cash_flow_month is not None else None
    month = cash_flow_month.month if cash_flow_month is not None else None
    return _render_page(request, db, current_user.id, year, month)


@router.patch("/{transfer_id}")
def update_transfer(
    request: Request,
    transfer_id: int,
    amount: float = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.update_transfer(db, transfer_id, schemas.TransferUpdate(amount=amount), current_user.id)
    return _render_page(request, db, current_user.id)


@router.delete("/{transfer_id}")
def delete_transfer(
    request: Request,
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.delete_transfer(db, transfer_id, current_user.id)
    return _render_page(request, db, current_user.id)
