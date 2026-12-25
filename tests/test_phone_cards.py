"""Phone cards and sheets on Goals, Credit and Assets (#276)."""

import html
import re

from fastapi.testclient import TestClient

# Without the app shell, whose loading skeletons repeat page text.
FRAGMENT = {"HX-Request": "true"}


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def test_goals_summary_totals_saved_and_target(client: TestClient) -> None:
    client.post(
        "/goals", data={"name": "Car", "target": "100000", "months": "6", "allocated": "2500"}
    )
    client.post("/goals", data={"name": "Trip", "target": "20000.50", "months": "1"})

    page = _text(client.get("/goals", headers=FRAGMENT).text)

    assert "Saved so far ₱2,500.00 of ₱120,000.50 across 2 goals" in page
    assert "1 month " in page


def test_credit_summary_totals_and_available(client: TestClient) -> None:
    client.post("/credit", data={"name": "Visa", "limit": "100000", "used": "90000"})
    client.post("/credit", data={"name": "Store card", "limit": "1000", "used": "1500"})

    page = _text(client.get("/credit", headers=FRAGMENT).text)

    assert "Used across 2 lines ₱91,500.00 of ₱101,000.00 limit · 91%" in page
    assert "Available ₱10,000.00" in page
    assert "Available -₱500.00" in page
    assert "Near limit" in page
    assert "Over limit" in page


def test_credit_summary_with_no_lines(client: TestClient) -> None:
    page = _text(client.get("/credit", headers=FRAGMENT).text)

    assert "Used across 0 lines ₱0.00 of ₱0.00 limit · 0%" in page


def test_rows_are_titled_sheets_with_an_add_bar(client: TestClient) -> None:
    for path, data, slug, noun in [
        ("/goals", {"name": "Car", "target": "1000", "months": "2"}, "goal", "goal"),
        ("/credit", {"name": "Visa", "limit": "1000"}, "credit", "credit line"),
        ("/assets", {"name": "House", "amount": "1000"}, "asset", "asset"),
    ]:
        page = client.post(path, data=data).text

        # What the card and sheet CSS, and ROW_SHEET, hang off.
        assert f'<div id="{path[1:]}-page" class="card-lists">' in page
        assert f'class="row-card row-{slug}"' in page
        assert f'data-sheet-title="Add {noun}"' in page
        assert f'data-sheet-title="Edit {noun}"' in page
        assert "data-sheet-backdrop" in page
        assert f'data-add-row="add-{slug}-row"' in page
        assert f'data-add-trigger="add-{slug}-trigger"' in page


def test_card_pages_rows_are_opened_as_sheets(client: TestClient) -> None:
    page = client.get("/goals").text

    match = re.search(r"const ROW_SHEET = (.*?)\.map\(", page, re.S)
    assert match is not None
    assert '".card-lists"' in match.group(1)
