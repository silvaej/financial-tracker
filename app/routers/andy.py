import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.andy import chat, llm, personas, photo, snapshot, verdict, view
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm, parse_optional_id
from app.templating import templates

router = APIRouter(prefix="/andy", tags=["andy"])


def _chat_state(db: Session, user_id: int, model: llm.Model | None) -> str:
    """ "hidden" without a model, "used_up" past today's messages, else "on"."""
    if model is None:
        return "hidden"
    used = crud.andy_messages_used(db, user_id, crud.today_for(db, user_id))
    return "used_up" if used >= chat.DAILY_LIMIT else "on"


@router.get("")
def index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    model: llm.Model | None = Depends(llm.get_model),
) -> HTMLResponse:
    template = "partials/andy_page.html" if request.headers.get("HX-Request") else "andy.html"
    symbol = crud.currency_symbol_for(current_user)
    data = view.page_data(db, current_user.id, symbol)
    data["chat"] = _chat_state(db, current_user.id, model)
    return templates.TemplateResponse(request, template, data)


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
    model: llm.Model | None,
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
    data["chat"] = _chat_state(db, user.id, model)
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
    model: llm.Model | None = Depends(llm.get_model),
) -> HTMLResponse:
    """Saves the spending accounts."""
    try:
        crud.set_spending_channels(db, current_user.id, set(spend))
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _page(request, db, current_user, name, price, channel_id, topic, model)


@router.post("/persona")
def save_persona(
    request: Request,
    persona: str = Form(...),
    # None when the field isn't shown, which keeps what was saved.
    note: str | None = Form(None),
    name: str = Form(""),
    price: str = Form(""),
    channel_id: str = Form(""),
    topic: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    model: llm.Model | None = Depends(llm.get_model),
) -> HTMLResponse:
    """Saves how Andy talks."""
    if persona not in personas.PERSONAS:
        raise HTTPException(status_code=422, detail="No such personality.")
    if note is not None:
        if len(note) > chat.NOTE_LIMIT:
            raise HTTPException(status_code=422, detail="Keep it to 120 characters.")
        note = chat.clean(note, chat.NOTE_LIMIT)
    crud.set_andy_persona(db, current_user.id, persona, note)
    return _page(request, db, current_user, name, price, channel_id, topic, model)


@router.post("/consent")
def consent(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """Agreement to send figures to the AI provider, asked before the first chat."""
    crud.agree_to_andy_chat(db, current_user.id)
    return HTMLResponse("")


def _agreed(db: Session, user_id: int, model: llm.Model | None) -> llm.Model:
    """The model, for a user who agreed to their data going to the provider."""
    if model is None:
        raise HTTPException(status_code=404, detail="Chat isn't set up.")
    settings = crud.andy_settings(db, user_id)
    if settings is None or settings.consented_at is None:
        raise HTTPException(status_code=403, detail="Agree to chat first.")
    return model


def _history(raw: str) -> list[llm.Turn]:
    """The last turns as the browser kept them; nothing is stored here."""
    try:
        rows: Any = json.loads(raw or "[]")
        turns = [llm.Turn(row["role"], str(row["text"])) for row in rows[-chat.HISTORY_TURNS :]]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Unreadable history.") from exc
    if any(turn.role not in ("user", "assistant") for turn in turns):
        raise HTTPException(status_code=422, detail="Unreadable history.")
    return turns


@router.post("/chat")
def send(
    request: Request,
    message: str = Form(""),
    history: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    model: llm.Model | None = Depends(llm.get_model),
) -> HTMLResponse:
    """A message and Andy's reply, appended to the conversation."""
    model = _agreed(db, current_user.id, model)
    message = message.strip()
    if not message or len(message) > chat.MESSAGE_LIMIT:
        raise HTTPException(status_code=422, detail="Write a message of up to 500 characters.")
    turns = _history(history)

    context: dict[str, Any] = {"message": message, "answer": None, "off": None}
    today = crud.today_for(db, current_user.id)
    if not crud.claim_andy_message(db, current_user.id, today, chat.DAILY_LIMIT):
        context.update(message="", off="used_up")
    else:
        symbol = crud.currency_symbol_for(current_user)
        try:
            context["answer"] = chat.ask(db, current_user.id, symbol, model, message, turns)
        except llm.ChatUnavailable:
            context["off"] = "down"
        else:
            if crud.andy_messages_used(db, current_user.id, today) >= chat.DAILY_LIMIT:
                context["off"] = "used_up"
    return templates.TemplateResponse(request, "partials/andy_chat.html", context)


@router.post("/photo")
def read_photo(
    request: Request,
    upload: UploadFile = File(..., alias="photo"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    model: llm.Model | None = Depends(llm.get_model),
) -> HTMLResponse:
    """Reads the item and price off a photo, which counts as one message."""
    model = _agreed(db, current_user.id, model)
    context: dict[str, Any] = {"found": None, "off": False}
    jpeg = photo.prepare(upload.file.read(photo.MAX_BYTES + 1))
    if jpeg is not None:
        today = crud.today_for(db, current_user.id)
        if not crud.claim_andy_message(db, current_user.id, today, chat.DAILY_LIMIT):
            context["off"] = True
        else:
            symbol = crud.currency_symbol_for(current_user)
            try:
                context["found"] = photo.read(db, current_user.id, symbol, model, jpeg)
            except llm.ChatUnavailable:
                context["off"] = True
    return templates.TemplateResponse(request, "partials/andy_photo.html", context)
