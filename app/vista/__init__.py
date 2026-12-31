"""Vantage Vista: shared bills, goals and accounts (#400). Kept apart from
app/crud.py, which holds each user's personal ledger."""

# crud and these modules use each other. Loading crud first gives one import
# order, whichever module is asked for.
from app import crud  # noqa: F401
