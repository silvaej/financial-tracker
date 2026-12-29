import re
from typing import Annotated, Any

from fastapi import Form, HTTPException
from pydantic import BeforeValidator
from pydantic_core import PydanticCustomError

# Plain digits, or commas grouping thousands, with up to two decimals. Matches
# static/js/money.js.
_AMOUNT = re.compile(r"\s*-?((\d+|[1-9]\d{0,2}(,\d{3})+)(\.\d{0,2})?|\.\d{1,2})\s*")


def parse_optional_id(raw: str) -> int | None:
    """An HTML <select> "no selection" option submits as an empty string, not
    an absent field -- see CLAUDE.md's "Optional FK form fields" note. Parse
    it into the int | None an optional FK actually needs."""
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        # A number input accepts "1e1", which int() does not.
        raise HTTPException(status_code=422, detail="Enter a whole number.") from exc


def _strip_commas(value: object) -> object:
    # Anything else is refused: "1,5" must not be stored as 15, nor "1e5" as
    # 100000.
    if not isinstance(value, str):
        return value
    if not _AMOUNT.fullmatch(value):
        raise PydanticCustomError("amount", "Enter an amount like 1,234.50")
    return value.replace(",", "")


# A form's money value, which money fields submit with commas (#284). Use as
# `amount: MoneyForm = REQUIRED`: a plain `float = Form(...)` drops the validator.
MoneyForm = Annotated[float, BeforeValidator(_strip_commas), Form()]
# "No default" for FastAPI; typed Any because mypy rejects `float = ...`.
REQUIRED: Any = ...
