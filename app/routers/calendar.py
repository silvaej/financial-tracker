from datetime import date as DateType

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, models
from app.auth import get_current_user
from app.database import get_db
from app.templating import templates

router = APIRouter(prefix="/calendar", tags=["calendar"])


@router.get("")
def index(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    template = (
        "partials/calendar_page.html" if request.headers.get("HX-Request") else "calendar.html"
    )
    return templates.TemplateResponse(
        request, template, crud.calendar_page_data(db, current_user.id, year, month)
    )


@router.get("/day")
def select_day(
    request: Request,
    year: int,
    month: int,
    date: DateType,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> HTMLResponse:
    """Re-renders only the day-detail panel -- not the whole page -- for a
    clicked grid day. Deliberately lighter than the full-page `_render_page()`
    pattern every mutating router in this app otherwise follows (see
    CLAUDE.md's "Fragment contract" note): that convention exists because a
    *mutation* there can affect dropdowns/balances all over the page, but
    this is a read-only selection scoped to one cell, so a small
    htmx-targeted swap of just `#calendar-day-detail` is the right amount of
    re-render. `year`/`month` are threaded through so the detail panel's own
    re-render still reflects whichever month is currently being viewed."""
    data = crud.calendar_page_data(db, current_user.id, year, month, date)
    return templates.TemplateResponse(request, "partials/calendar_day_detail.html", data)
