from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm
from app.templating import templates

router = APIRouter(prefix="/transfers", tags=["transfers"])


def _render_board_month(
    request: Request, db: Session, user_id: int, payout_id: int | None
) -> HTMLResponse:
    """The page on the month of the board that was acted on."""
    year, month = (
        (None, None) if payout_id is None else crud.payout_year_month(db, payout_id, user_id)
    )
    response = templates.TemplateResponse(
        request, "partials/cashflow_page.html", crud.cashflow_page_data(db, user_id, year, month)
    )
    response.headers["HX-Trigger"] = "pendingChanged"
    return response


@router.post("")
def create_transfer(
    request: Request,
    payout_id: int = Form(...),
    from_channel_id: int = Form(...),
    to_channel_id: int | None = Form(None),
    # The phone's one "To" list: "channel-<id>" or "goal-<id>".
    destination: str = Form(""),
    amount: MoneyForm = REQUIRED,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    kind, _, target = destination.partition("-")
    if destination:
        if kind not in ("channel", "goal") or not target.isdecimal():
            raise HTTPException(status_code=422, detail="Choose where the money goes.")
        to_channel_id = int(target) if kind == "channel" else None
    if to_channel_id == from_channel_id:
        raise HTTPException(status_code=422, detail="Choose a different channel to send to.")
    try:
        if kind == "goal":
            crud.create_goal_contribution(
                db,
                schemas.GoalContributionCreate(
                    goal_id=int(target),
                    channel_id=from_channel_id,
                    payout_id=payout_id,
                    amount=amount,
                ),
                current_user.id,
            )
        elif to_channel_id is not None:
            crud.create_transfer(
                db,
                schemas.TransferCreate(
                    payout_id=payout_id,
                    from_channel_id=from_channel_id,
                    to_channel_id=to_channel_id,
                    amount=amount,
                ),
                current_user.id,
            )
        else:
            raise HTTPException(status_code=422, detail="Choose where the money goes.")
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board_month(request, db, current_user.id, payout_id)


@router.patch("/{transfer_id}")
def update_transfer(
    request: Request,
    transfer_id: int,
    amount: MoneyForm = REQUIRED,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    transfer = crud.update_transfer(
        db, transfer_id, schemas.TransferUpdate(amount=amount), current_user.id
    )
    return _render_board_month(
        request, db, current_user.id, transfer.payout_id if transfer else None
    )


@router.delete("/{transfer_id}")
def delete_transfer(
    request: Request,
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    payout_id = crud.delete_transfer(db, transfer_id, current_user.id)
    return _render_board_month(request, db, current_user.id, payout_id)


@router.patch("/{transfer_id}/sent")
def mark_transfer_sent(
    request: Request,
    transfer_id: int,
    sent: bool = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        payout_id = crud.set_move_sent(db, models.Transfer, transfer_id, current_user.id, sent)
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board_month(request, db, current_user.id, payout_id)
