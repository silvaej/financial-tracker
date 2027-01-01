from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.andy import personas, snapshot, verdict, view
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
        persona = personas.get(crud.andy_persona(db, current_user.id))
        answer = view.answer_for(db, current_user.id, figures, purchase, symbol, persona)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "partials/andy_answer.html", {"answer": answer})


@router.post("/ask/{topic}")
def ask(
    request: Request,
    topic: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """A starting question and this month's insights, appended."""
    if topic not in view.QUESTIONS:
        raise HTTPException(status_code=404, detail="No such question.")
    symbol = crud.currency_symbol_for(current_user)
    persona = personas.get(crud.andy_persona(db, current_user.id))
    month = view.month_for(db, current_user.id, topic, symbol, persona)
    return templates.TemplateResponse(request, "partials/andy_insights.html", {"month": month})


def _page(
    request: Request,
    db: Session,
    user: models.User,
    name: str,
    price: str,
    channel_id: str,
    topic: str,
) -> HTMLResponse:
    """The whole page, with what was being looked at answered again."""
    try:
        purchase = None
        paying = parse_optional_id(channel_id)
        if paying is not None:
            purchase = schemas.PurchaseCheck(
                name=name, amount=float(price.replace(",", "")), channel_id=paying
            )
        symbol = crud.currency_symbol_for(user)
        data = view.page_data(
            db, user.id, symbol, purchase, topic if topic in view.QUESTIONS else None
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "partials/andy_page.html", data)


@router.post("/settings")
def save_settings(
    request: Request,
    spend: list[int] = Form([]),
    name: str = Form(""),
    price: str = Form(""),
    channel_id: str = Form(""),
    topic: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """Saves the spending accounts."""
    try:
        crud.set_spending_channels(db, current_user.id, set(spend))
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _page(request, db, current_user, name, price, channel_id, topic)


@router.post("/persona")
def save_persona(
    request: Request,
    persona: str = Form(...),
    name: str = Form(""),
    price: str = Form(""),
    channel_id: str = Form(""),
    topic: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """Saves how Andy talks."""
    if persona not in personas.PERSONAS:
        raise HTTPException(status_code=422, detail="No such personality.")
    crud.set_andy_persona(db, current_user.id, persona)
    return _page(request, db, current_user, name, price, channel_id, topic)
