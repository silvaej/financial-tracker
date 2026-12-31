from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app import crud, models
from app.auth import get_current_user
from app.database import get_db
from app.image_uploads import read_receipt_upload
from app.templating import templates
from app.vista import plot, receipts
from app.vista.core import VistaError

router = APIRouter(prefix="/cashflow", tags=["cashflow"])

MAX_RECEIPT_BYTES = 5 * 1024 * 1024


async def receipt_uploads(receipt: list[UploadFile] = File(...)) -> list[tuple[str, bytes, str]]:
    found = []
    for file in receipt:
        read = await read_receipt_upload(file, max_bytes=MAX_RECEIPT_BYTES)
        if read is not None:
            found.append((file.filename or "receipt", *read))
    return found


def _render_page(
    request: Request, db: Session, user_id: int, year: int | None = None, month: int | None = None
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "partials/cashflow_page.html", crud.cashflow_page_data(db, user_id, year, month)
    )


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


@router.get("/pending")
def pending(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """The menu's count of transfers left to send, for the side menu and (out
    of band) the phone's tab bar. Empty at zero."""
    count = crud.pending_transfer_count(db, current_user.id)
    text = str(count) if count else ""
    return HTMLResponse(f'{text}<span id="tabbar-pending" hx-swap-oob="innerHTML">{text}</span>')


@router.post("/nudge/dismiss")
def dismiss_nudge(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.dismiss_nudge(db, current_user.id, "cashflow")
    return _render_page(request, db, current_user.id)


@router.post("/notice/dismiss")
def dismiss_payout_notice(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    crud.dismiss_payout_notice(db, current_user)
    return _render_page(request, db, current_user.id, year, month)


def _render_board(request: Request, db: Session, user_id: int, payout_id: int) -> HTMLResponse:
    """The page on the month of the board that was acted on, telling the menu
    to recount."""
    response = _render_page(request, db, user_id, *crud.payout_year_month(db, payout_id, user_id))
    response.headers["HX-Trigger"] = "pendingChanged"
    return response


@router.post("/{payout_id}/shares")
def add_shares(
    request: Request,
    payout_id: int,
    vista_id: int = Form(...),
    from_channel_id: int = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """ "Add {Vista} to this payout"."""
    try:
        plot.plot(db, vista_id, current_user.id, payout_id, from_channel_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.patch("/shares/{transfer_id}/sent")
def mark_share_sent(
    request: Request,
    transfer_id: int,
    sent: bool = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        payout_id = plot.set_sent(db, current_user.id, transfer_id, sent)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VistaError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


def _own_share(db: Session, user_id: int, transfer_id: int) -> tuple[models.VistaTransfer, int]:
    try:
        row, payout_id = plot.own(db, user_id, transfer_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if row.member.left_on is not None:
        raise HTTPException(status_code=404, detail="You've left this Vista.")
    return row, payout_id


@router.post("/shares/{transfer_id}/receipts")
def attach_receipts(
    request: Request,
    transfer_id: int,
    files: list[tuple[str, bytes, str]] = Depends(receipt_uploads),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    row, payout_id = _own_share(db, current_user.id, transfer_id)
    try:
        receipts.add(db, row, files)
    except VistaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.get("/shares/{transfer_id}/receipts/{receipt_id}")
def view_own_receipt(
    transfer_id: int,
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    row, _ = _own_share(db, current_user.id, transfer_id)
    receipt = next((r for r in row.receipts if r.id == receipt_id), None)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Receipt not found.")
    return Response(content=receipt.data, media_type=receipt.mimetype)


@router.delete("/shares/{transfer_id}/receipts/{receipt_id}")
def remove_receipt(
    request: Request,
    transfer_id: int,
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    row, payout_id = _own_share(db, current_user.id, transfer_id)
    try:
        receipts.remove(db, row, receipt_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.delete("/shares/{transfer_id}")
def remove_share(
    request: Request,
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        payout_id = plot.unplot(db, current_user.id, transfer_id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VistaError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.post("/{payout_id}/steps/{channel_id}/sent")
def mark_step_sent(
    request: Request,
    payout_id: int,
    channel_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.set_step_sent(db, payout_id, channel_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.post("/{payout_id}/top-up")
def add_top_ups(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.add_top_ups(db, payout_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.delete("/{payout_id}/top-up")
def remove_top_ups(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.remove_top_ups(db, payout_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.post("/{payout_id}/bills/{expense_id}/paid")
def mark_bill_paid(
    request: Request,
    payout_id: int,
    expense_id: int,
    paid: bool = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.set_bill_paid(db, payout_id, expense_id, current_user.id, paid)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.post("/{payout_id}/order")
def save_map_order(
    request: Request,
    payout_id: int,
    channel_ids: str = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    parts = channel_ids.split(",")
    if not all(part.isdecimal() for part in parts):
        raise HTTPException(status_code=422, detail="That order couldn't be read.")
    try:
        crud.set_map_order(db, payout_id, [int(part) for part in parts], current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)


@router.delete("/{payout_id}/order")
def reset_map_order(
    request: Request,
    payout_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.reset_map_order(db, payout_id, current_user.id)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board(request, db, current_user.id, payout_id)
