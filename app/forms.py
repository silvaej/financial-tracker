import re
from typing import Annotated, Any

from fastapi import Form
from pydantic import BeforeValidator

_GROUPED = re.compile(r"\s*-?\d{1,3}(,\d{3})+(\.\d*)?\s*")


def parse_optional_id(raw: str) -> int | None:
    """An HTML <select> "no selection" option submits as an empty string, not
    an absent field -- see CLAUDE.md's "Optional FK form fields" note. Parse
    it into the int | None an optional FK actually needs."""
    return int(raw) if raw else None


def _strip_commas(value: object) -> object:
    # Only commas that group thousands: "1,5" is left to fail rather than be
    # stored as 15.
    if isinstance(value, str) and _GROUPED.fullmatch(value):
        return value.replace(",", "")
    return value


# A form's money value, which money fields submit with commas (#284). Use as
# `amount: MoneyForm = REQUIRED`: a plain `float = Form(...)` drops the validator.
MoneyForm = Annotated[float, BeforeValidator(_strip_commas), Form()]
# "No default" for FastAPI; typed Any because mypy rejects `float = ...`.
REQUIRED: Any = ...
