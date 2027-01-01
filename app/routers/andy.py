from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.andy import snapshot, verdict, view
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm, parse_optional_id
from app.templating import templates

router = APIRouter(prefix="/andy", tags=["andy"])


@router.get("")
def index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    template = "partials/andy_page.html" if request.headers.get("HX-Request") else "andy.html"
    symbol = crud.currency_symbol_for(current_user)
    return templates.TemplateResponse(
        request, template, view.page_data(db, current_user.id, symbol)
    )


@router.post("/check")
def check(
    request: Request,
    name: str = Form(""),
    price: MoneyForm = REQUIRED,
    channel_id: int = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """One question and its answer, appended to the conversation."""
    purchase = schemas.PurchaseCheck(name=name, amount=price, channel_id=channel_id)
    figures = snapshot.load(db, current_user.id)
    if verdict.missing_setup(figures) is not None:
        raise HTTPException(status_code=409, detail="Finish setting up before checking.")
    symbol = crud.currency_symbol_for(current_user)
    try:
        answer = view.answer_for(db, current_user.id, figures, purchase, symbol)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "partials/andy_answer.html", {"answer": answer})


@router.post("/settings")
def save_settings(
    request: Request,
    spend: list[int] = Form([]),
    name: str = Form(""),
    price: str = Form(""),
    channel_id: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """Saves the spending accounts. The purchase being looked at, if any, comes
    along so its answer is worked out again with them."""
    try:
        crud.set_spending_channels(db, current_user.id, set(spend))
        purchase = None
        paying = parse_optional_id(channel_id)
        if paying is not None:
            purchase = schemas.PurchaseCheck(
                name=name, amount=float(price.replace(",", "")), channel_id=paying
            )
        symbol = crud.currency_symbol_for(current_user)
        data = view.page_data(db, current_user.id, symbol, purchase)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "partials/andy_page.html", data)
