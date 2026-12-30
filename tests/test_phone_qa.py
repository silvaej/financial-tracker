"""Fixes from phone and desktop QA after #276."""

import re
from pathlib import Path

from fastapi.testclient import TestClient

APP = Path(__file__).resolve().parent.parent / "app"
CSS = (APP / "static" / "css" / "input.css").read_text(encoding="utf-8")


def _blocks(query: str) -> str:
    """Every top-level @media block for `query`, joined."""
    found = re.findall(rf"^@media {re.escape(query)} \{{\n(.*?)^\}}", CSS, re.M | re.S)
    return "\n".join(found)


def _font_size(css: str, selector: str) -> str:
    rule = re.search(rf"^ *{re.escape(selector)} \{{([^{{}}]*)", css, re.M)
    assert rule is not None, selector
    size = re.search(r"font-size: ([^;]+);", rule[1])
    assert size is not None, selector
    return size[1]


def test_every_phone_field_is_16px() -> None:
    assert _font_size(_blocks("(max-width: 767px)"), ".field") == "16px"


def test_phone_text_is_in_scale_with_the_fields() -> None:
    phone = _blocks("(max-width: 767px)")

    assert _font_size(phone, ".group-title") == "0.875rem"
    assert _font_size(phone, "& .onboard-sub") == "0.875rem"
    assert _font_size(phone, '& td[data-label="Payout day"]') == "0.875rem"
    assert _font_size(phone, '& td[data-label="Income"]') == "1.25rem"
    assert _font_size(phone, '& td[data-label="Used"]') == "1.25rem"


def test_small_phone_bill_rows_stack_the_amount_over_the_buttons() -> None:
    small = _blocks("(max-width: 389px)")

    assert "tr.row-card.row-bill:not(" in small
    assert "grid-template-columns: 2.25rem minmax(0, 1fr) auto;" in small
    assert re.search(r"& td\.led-actions \{\s*grid-area: 2 / 3;", small)


def test_bill_channel_and_qr_button_flow_as_text() -> None:
    assert re.search(
        r'tr\.row-card\.row-bill td\[data-label="Channel"\] \{\s*overflow-wrap: anywhere;'
        r"""\s*& \[class\*="view-"\] > \.inline-flex \{\s*display: inline;""",
        _blocks("(max-width: 767px)"),
    )


def test_calendar_month_arrows_have_a_size(client: TestClient) -> None:
    page = client.get("/calendar", headers={"HX-Request": "true"}).text

    for label in ("Previous month", "Next month"):
        arrow = re.search(rf'aria-label="{label}".*?<svg([^>]*)>', page, re.S)
        assert arrow is not None
        assert 'class="w-4 h-4 md:w-3.5 md:h-3.5"' in arrow[1]


def test_calendar_outlines_the_picked_day_at_every_width() -> None:
    base = (APP / "templates" / "base.html").read_text(encoding="utf-8")
    outline = re.search(r"function outlinePickedDay\(\) \{(.*?)\n      \}", base, re.S)

    assert outline is not None
    assert "cal-day-selected" in outline[1]
    assert "phoneLayout" not in outline[1]


def test_a_requests_spinner_does_not_take_the_button_label() -> None:
    # The spinner animates ::after, so a label drawn there would spin with it.
    spinner = re.search(r"\.icon-btn\.htmx-request::after \{[^}]*animate-spin", CSS)
    labels = re.findall(r"(\S+)::(\w+) \{\s*content: attr\(data-sheet-text\);", CSS)

    assert spinner is not None
    assert labels
    assert {pseudo for _, pseudo in labels} == {"before"}


def test_the_rail_logo_holds_still_while_the_rail_collapses() -> None:
    # Re-centring it on collapse made the mark jump while the width moved.
    assert ".rail.w-16 .rail-head" not in CSS


def test_the_maps_popover_leaves_room_for_the_channel_badge() -> None:
    assert ":is(.led, .map-pop) :is(.name-badge, .badge-select).has-badge > .field {" in CSS
