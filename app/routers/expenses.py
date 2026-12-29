from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm, parse_optional_id
from app.templating import templates

router = APIRouter(prefix="/expenses", tags=["expenses"])


def _render_page(request: Request, db: Session, user_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/expenses_page.html", crud.expenses_page_data(db, user_id)
    )


@router.post("/notice/dismiss")
def dismiss_payout_notice(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.dismiss_payout_notice(db, current_user)
    return _render_page(request, db, current_user.id)


@router.get("")
def index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    template = (
        "partials/expenses_page.html" if request.headers.get("HX-Request") else "expenses.html"
    )
    return templates.TemplateResponse(
        request, template, crud.expenses_page_data(db, current_user.id)
    )


@router.post("")
def create_expense(
    request: Request,
    name: str = Form(...),
    amount: MoneyForm = REQUIRED,
    channel_id: int = Form(...),
    payout_template_id: int = Form(...),
    category_id: str = Form(""),
    due_day: str = Form(""),
    paid: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        expense = crud.create_expense(
            db,
            schemas.ExpenseCreate(
                name=name,
                amount=amount,
                channel_id=channel_id,
                payout_template_id=payout_template_id,
                category_id=parse_optional_id(category_id),
                due_day=parse_optional_id(due_day),
            ),
            current_user.id,
        )
        if paid:
            crud.set_expense_paid(db, expense.id, current_user.id, True)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/{expense_id}")
def update_expense(
    request: Request,
    expense_id: int,
    name: str = Form(...),
    amount: MoneyForm = REQUIRED,
    channel_id: int = Form(...),
    payout_template_id: int = Form(...),
    category_id: str = Form(""),
    due_day: str = Form(""),
    paid: bool | None = Form(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.update_expense(
            db,
            expense_id,
            schemas.ExpenseUpdate(
                name=name,
                amount=amount,
                channel_id=channel_id,
                payout_template_id=payout_template_id,
                category_id=parse_optional_id(category_id),
                due_day=parse_optional_id(due_day),
            ),
            current_user.id,
        )
        if paid is not None:
            crud.set_expense_paid_if_changed(db, expense_id, current_user.id, paid)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/{expense_id}/paid")
def update_expense_paid(
    request: Request,
    expense_id: int,
    paid: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.set_expense_paid(db, expense_id, current_user.id, paid)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.patch("/{expense_id}/active")
def update_expense_active(
    request: Request,
    expense_id: int,
    active: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.set_expense_active(db, expense_id, current_user.id, active)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)


@router.delete("/{expense_id}")
def delete_expense(
    request: Request,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.delete_expense(db, expense_id, current_user.id)
    return _render_page(request, db, current_user.id)
