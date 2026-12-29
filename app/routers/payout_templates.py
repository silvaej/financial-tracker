from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm, parse_optional_id
from app.templating import templates

router = APIRouter(prefix="/payout-templates", tags=["payout-templates"])


def _render_page(request: Request, db: Session, user_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/expenses_page.html", crud.expenses_page_data(db, user_id)
    )


@router.post("")
def create_payout_template(
    request: Request,
    income_amount: MoneyForm = 0,
    receiving_channel_id: str = Form(""),
    payout_day: int = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.create_payout_template(
            db,
            schemas.PayoutTemplateCreate(
                income_amount=income_amount,
                receiving_channel_id=parse_optional_id(receiving_channel_id),
                payout_day=payout_day,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except crud.PayoutTemplateCapExceededError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except crud.PayoutTemplateDuplicatePayoutDayError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/count")
def update_payouts_per_month(
    request: Request,
    # payout_day is unique per user, so there can't be more than 31.
    payouts_per_month: int = Form(..., ge=1, le=31),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.update_payouts_per_month(db, current_user, payouts_per_month)
    return _render_page(request, db, current_user.id)


@router.patch("/{payout_template_id}")
def update_payout_template(
    request: Request,
    payout_template_id: int,
    income_amount: MoneyForm = REQUIRED,
    receiving_channel_id: str = Form(""),
    payout_day: int = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.update_payout_template(
            db,
            payout_template_id,
            schemas.PayoutTemplateUpdate(
                income_amount=income_amount,
                receiving_channel_id=parse_optional_id(receiving_channel_id),
                payout_day=payout_day,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except crud.PayoutTemplateDuplicatePayoutDayError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.delete("/{payout_template_id}")
def delete_payout_template(
    request: Request,
    payout_template_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.delete_payout_template(db, payout_template_id, current_user.id)
    except crud.PayoutTemplateInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)
