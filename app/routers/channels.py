from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.image_uploads import read_image_upload
from app.templating import templates

router = APIRouter(prefix="/channels", tags=["channels"])

MAX_LOGO_BYTES = 300 * 1024
# Phone screenshots of a bank/e-wallet QR code run bigger than the logo cap
# above can comfortably hold (#243).
MAX_QR_BYTES = 1024 * 1024


def _render_page(request: Request, db: Session, user_id: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/expenses_page.html", crud.expenses_page_data(db, user_id)
    )


async def _read_logo(logo: UploadFile | None) -> tuple[bytes, str] | None:
    return await read_image_upload(logo, max_bytes=MAX_LOGO_BYTES, label="Logo")


async def _read_qr(qr: UploadFile | None) -> tuple[bytes, str] | None:
    return await read_image_upload(qr, max_bytes=MAX_QR_BYTES, label="QR code")


@router.get("")
def index(
    request: Request,
    q: str = "",
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "partials/expenses_page.html",
        crud.expenses_page_data(db, current_user.id, channel_q=q),
    )


@router.post("")
async def create_channel(
    request: Request,
    name: str = Form(...),
    color: str = Form("#8a8a8a"),
    channel_type: str = Form(""),
    badge_label: str = Form(""),
    logo: UploadFile | None = File(None),
    qr: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    logo_payload = await _read_logo(logo)
    qr_payload = await _read_qr(qr)
    try:
        channel = crud.create_channel(
            db,
            schemas.ChannelCreate(
                name=name,
                color=color,
                channel_type=channel_type or None,
                badge_label=badge_label[:4] or None,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if logo_payload is not None:
        crud.set_channel_logo(db, channel.id, logo_payload[0], logo_payload[1], current_user.id)
    if qr_payload is not None:
        crud.set_channel_qr(db, channel.id, qr_payload[0], qr_payload[1], current_user.id)
    return _render_page(request, db, current_user.id)


@router.patch("/{channel_id}")
async def update_channel(
    request: Request,
    channel_id: int,
    name: str = Form(...),
    color: str = Form(...),
    channel_type: str = Form(""),
    current_amount: float = Form(0),
    logo: UploadFile | None = File(None),
    qr: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    logo_payload = await _read_logo(logo)
    qr_payload = await _read_qr(qr)
    crud.update_channel(
        db,
        channel_id,
        schemas.ChannelUpdate(
            name=name,
            color=color,
            channel_type=channel_type or None,
            current_amount=current_amount,
        ),
        current_user.id,
    )
    if logo_payload is not None:
        crud.set_channel_logo(db, channel_id, logo_payload[0], logo_payload[1], current_user.id)
    if qr_payload is not None:
        crud.set_channel_qr(db, channel_id, qr_payload[0], qr_payload[1], current_user.id)
    return _render_page(request, db, current_user.id)


@router.delete("/{channel_id}/logo")
def delete_channel_logo(
    request: Request,
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.clear_channel_logo(db, channel_id, current_user.id)
    return _render_page(request, db, current_user.id)


@router.get("/{channel_id}/logo")
def get_channel_logo(
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    channel = crud.get_channel_logo(db, channel_id, current_user.id)
    if channel is None or channel.logo_data is None or channel.logo_mimetype is None:
        raise HTTPException(status_code=404, detail="No logo for this channel.")
    return Response(
        content=channel.logo_data,
        media_type=channel.logo_mimetype,
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{channel_id}/qr")
def delete_channel_qr(
    request: Request,
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.clear_channel_qr(db, channel_id, current_user.id)
    return _render_page(request, db, current_user.id)


@router.get("/{channel_id}/qr")
def get_channel_qr(
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    channel = crud.get_channel_qr(db, channel_id, current_user.id)
    if channel is None or channel.qr_data is None or channel.qr_mimetype is None:
        raise HTTPException(status_code=404, detail="No QR code for this channel.")
    # A QR code encodes real account/payment details, unlike the purely
    # cosmetic channel logo above -- no-store rather than that route's
    # short-lived private cache, per #243's "Things to watch".
    return Response(
        content=channel.qr_data,
        media_type=channel.qr_mimetype,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def _render_cashflow(
    request: Request, db: Session, user_id: int, cash_flow_month_id: int
) -> HTMLResponse:
    """Re-renders Cash Flow for the same month a placement action just
    touched, rather than whatever month cashflow_page_data would default
    to (#240 phase 5b)."""
    cash_flow_month = db.get(models.CashFlowMonth, cash_flow_month_id)
    year = cash_flow_month.year if cash_flow_month is not None else None
    month = cash_flow_month.month if cash_flow_month is not None else None
    return templates.TemplateResponse(
        request,
        "partials/cashflow_page.html",
        crud.cashflow_page_data(db, user_id, year, month),
    )


@router.post("/{channel_id}/placement")
def create_channel_placement(
    request: Request,
    channel_id: int,
    cash_flow_month_id: int = Form(...),
    x: float = Form(...),
    y: float = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.place_channel(db, cash_flow_month_id, channel_id, x, y, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_cashflow(request, db, current_user.id, cash_flow_month_id)


@router.patch("/{channel_id}/placement")
def update_channel_placement(
    channel_id: int,
    data: schemas.PlacementUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    crud.place_channel(db, data.cash_flow_month_id, channel_id, data.x, data.y, current_user.id)
    return Response(status_code=204)


@router.delete("/{channel_id}/placement")
def delete_channel_placement(
    request: Request,
    channel_id: int,
    cash_flow_month_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.remove_channel_placement(db, cash_flow_month_id, channel_id, current_user.id)
    return _render_cashflow(request, db, current_user.id, cash_flow_month_id)


@router.delete("/{channel_id}")
def delete_channel(
    request: Request,
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.delete_channel(db, channel_id, current_user.id)
    except crud.ChannelInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_page(request, db, current_user.id)
