"""The current date as a user sees it, from their account's timezone.
Sessions, signup keys and stored timestamps stay on UTC and don't use this."""

from contextlib import suppress
from datetime import UTC, date, datetime, tzinfo
from zoneinfo import ZoneInfo


def utcnow() -> datetime:
    """The instant `today_in` reads. Tests pin this."""
    return datetime.now(UTC)


def today_in(timezone: str | None) -> date:
    """Today in `timezone`, or in UTC if none is set or it isn't recognised."""
    zone: tzinfo = UTC
    if timezone:
        with suppress(KeyError, ValueError, OSError):
            zone = ZoneInfo(timezone)
    return utcnow().astimezone(zone).date()
