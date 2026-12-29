import csv
from io import StringIO

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app import crud, models
from app.auth import get_current_user
from app.database import get_db

router = APIRouter(prefix="/export", tags=["export"])


_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@")


def _sanitize_cell(value: object) -> object:
    # A user-controlled name/label starting with =, +, -, or @ triggers
    # formula execution when the exported CSV is opened in Excel/Google
    # Sheets -- prefixing with a leading apostrophe (the standard mitigation)
    # forces spreadsheet apps to treat it as literal text. Only string cells
    # can carry this risk; amounts are always numbers. See issue #74.
    if isinstance(value, str) and value.startswith(_FORMULA_TRIGGER_CHARS):
        return f"'{value}"
    return value


def _csv_response(rows: list[list[object]], header: list[str], filename: str) -> Response:
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows([_sanitize_cell(cell) for cell in row] for row in rows)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/channels.csv")
def export_channels(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    channels = crud.list_channels(db, current_user.id)
    rows: list[list[object]] = [
        [c.name, c.color, c.channel_type or "", c.current_amount] for c in channels
    ]
    return _csv_response(rows, ["Name", "Color", "Type", "Actual Balance"], "channels.csv")


@router.get("/payout-templates.csv")
def export_payout_templates(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    payout_templates = crud.list_payout_templates(db, current_user.id)
    rows = [
        [
            crud.ordinal_label(p.payout_day),
            p.income_amount,
            p.receiving_channel.name if p.receiving_channel else "",
        ]
        for p in payout_templates
    ]
    return _csv_response(
        rows, ["Payout Day", "Income Amount", "Receiving Channel"], "payout-templates.csv"
    )


@router.get("/expenses.csv")
def export_expenses(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    expenses = crud.list_expenses(db, current_user.id)
    rows: list[list[object]] = [
        [
            e.name,
            e.amount,
            e.channel.name,
            crud.ordinal_label(e.payout_template.payout_day) if e.payout_template else "",
        ]
        for e in expenses
    ]
    return _csv_response(rows, ["Name", "Amount", "Channel", "Payout"], "expenses.csv")


@router.get("/one-time-expenses.csv")
def export_one_time_expenses(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    expenses = crud.list_one_time_expenses(db, current_user.id)
    rows: list[list[object]] = [
        [
            e.name,
            e.amount,
            e.date.isoformat(),
            crud.month_label(e.date.year, e.date.month),
            e.channel.name,
            e.category.name if e.category else "",
            crud.ordinal_label(e.payout.payout_template.payout_day),
        ]
        for e in expenses
    ]
    return _csv_response(
        rows,
        ["Name", "Amount", "Date", "Month", "Channel", "Category", "Payout"],
        "one-time-expenses.csv",
    )


@router.get("/transfers.csv")
def export_transfers(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    transfers = crud.list_all_transfers(db, current_user.id)
    rows = [
        [
            crud.month_label(t.payout.date.year, t.payout.date.month),
            t.from_channel.name,
            t.to_channel.name,
            t.amount,
            crud.ordinal_label(t.payout.payout_template.payout_day),
        ]
        for t in transfers
    ]
    return _csv_response(
        rows, ["Month", "From Channel", "To Channel", "Amount", "Payout"], "transfers.csv"
    )
