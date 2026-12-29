from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models, schemas
from app.auth import get_current_user
from app.database import get_db
from app.forms import REQUIRED, MoneyForm
from app.templating import templates

router = APIRouter(prefix="/goal-contributions", tags=["goal-contributions"])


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
def create_goal_contribution(
    request: Request,
    goal_id: int = Form(...),
    channel_id: int = Form(...),
    payout_id: int = Form(...),
    amount: MoneyForm = REQUIRED,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        crud.create_goal_contribution(
            db,
            schemas.GoalContributionCreate(
                goal_id=goal_id,
                channel_id=channel_id,
                payout_id=payout_id,
                amount=amount,
            ),
            current_user.id,
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board_month(request, db, current_user.id, payout_id)


@router.patch("/{contribution_id}")
def update_goal_contribution(
    request: Request,
    contribution_id: int,
    amount: MoneyForm = REQUIRED,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    contribution = crud.update_goal_contribution(
        db, contribution_id, schemas.GoalContributionUpdate(amount=amount), current_user.id
    )
    return _render_board_month(
        request, db, current_user.id, contribution.payout_id if contribution else None
    )


@router.delete("/{contribution_id}")
def delete_goal_contribution(
    request: Request,
    contribution_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    payout_id = crud.delete_goal_contribution(db, contribution_id, current_user.id)
    return _render_board_month(request, db, current_user.id, payout_id)


@router.patch("/{contribution_id}/sent")
def mark_goal_contribution_sent(
    request: Request,
    contribution_id: int,
    sent: bool = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    try:
        payout_id = crud.set_move_sent(
            db, models.GoalContribution, contribution_id, current_user.id, sent
        )
    except crud.OwnershipError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _render_board_month(request, db, current_user.id, payout_id)
