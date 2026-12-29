"""The shared page and table pieces (#270): info icon, filter dialog, pager.

Filtering and paging run in app/static/js/list-tools.js, so these assert on
the markup that script reads.
"""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import payout_id

_CSS = Path("app/static/css/input.css").read_text(encoding="utf-8")


def _create_channel(client: TestClient, name: str, channel_type: str = "") -> str:
    response = client.post("/channels", data={"name": name, "channel_type": channel_type})
    ids = re.findall(r'hx-delete="/channels/(\d+)"', response.text)
    return ids[-1]


def _section(html: str, list_id: str) -> str:
    """The markup from one [data-list] section up to the next one."""
    start = html.index(f'data-list="{list_id}"')
    end = html.find('data-list="', start + 20)
    return html[start:] if end == -1 else html[start:end]


def _row(html: str, name: str) -> str:
    match = re.search(rf'<tr data-row[^>]*data-f-name="{re.escape(name)}"[^>]*>', html)
    assert match is not None, name
    return match.group(0)


@pytest.mark.parametrize(
    ("path", "title", "description"),
    [
        ("/", "Overview", "Net worth and progress at a glance"),
        ("/expenses", "Expenses", "Channels, recurring payouts, and recurring bills"),
        ("/cashflow", "Cash Flow", "Your transfers for each payout, in the order to send them"),
        ("/goals", "Goals", "Savings targets and the pace to hit them"),
        ("/credit", "Credit", "Credit lines and how close they are to their limit"),
        ("/assets", "Assets", "What you own, at a glance"),
        ("/calendar", "Calendar", "Bills, one-time expenses and expected payouts"),
        ("/account", "Account", "Manage your profile and preferences"),
        ("/nope", "Page not found", "The page you"),
    ],
)
def test_page_description_sits_behind_info_icon(
    client: TestClient, path: str, title: str, description: str
) -> None:
    html = client.get(path).text
    content = html.split('id="page-content"', 1)[1].split('id="page-skeleton-overlay"', 1)[0]

    assert 'class="page-sub"' not in content
    assert f'aria-label="About {title}"' in content
    tip = re.search(
        r'role="tooltip" id="about-[\w-]+">(?:<span class="max-md:hidden">)?([^<]*)</span>', content
    )
    assert tip is not None
    assert tip.group(1).startswith(description)
    assert not tip.group(1).endswith(".")


def test_skeletons_have_no_focusable_info_button(client: TestClient) -> None:
    html = client.get("/goals").text
    skeletons = html.split('id="page-skeleton-overlay"', 1)[1].split('<nav class="tabbar"', 1)[0]

    assert 'class="page-sub"' not in skeletons
    assert 'class="info"' in skeletons
    assert "About " not in skeletons


@pytest.mark.parametrize("path", ["/login", "/signup", "/terms"])
def test_signed_out_pages_keep_a_visible_line(client: TestClient, path: str) -> None:
    html = client.get(path).text

    assert 'class="page-sub"' in html
    assert 'class="info-tip"' not in html


@pytest.mark.parametrize(
    ("path", "lists"),
    [
        ("/expenses", ["channels", "categories", "expenses", "one-time"]),
        ("/goals", ["goals"]),
        ("/credit", ["credit"]),
        ("/assets", ["assets"]),
    ],
)
def test_lists_have_filter_button_dialog_and_pager(
    client: TestClient, path: str, lists: list[str]
) -> None:
    html = client.get(path).text

    assert "Filter by name" not in html
    assert 'type="search"' not in html
    for list_id in lists:
        section = _section(html, list_id)
        assert f'data-filter-open="filter-{list_id}"' in section
        assert re.search(rf'id="filter-{list_id}"\s+data-filter-dialog', section)
        assert 'role="dialog"' in section
        assert 'aria-modal="true"' in section
        assert "data-filter-reset" in section
        assert "data-filter-apply" in section
        assert "match these filters" in section
        assert "data-pager" in section
    assert "js/list-tools.js?v=6" in html


def test_payouts_list_is_paged_but_not_filtered(client: TestClient) -> None:
    section = _section(client.get("/expenses").text, "payouts")

    assert "data-pager" in section
    assert "data-filter-open" not in section


def _other_assets(client: TestClient) -> str:
    """The Assets page from its second list on: channels come first."""
    page = client.get("/assets").text.split('id="page-skeleton-overlay"')[0]
    return page[page.index('data-list="assets"') :]


def test_pager_counts_pages_of_ten(client: TestClient) -> None:
    empty = _other_assets(client)
    assert re.search(r"data-pager-range>\s*0 of 0\s*<", empty)

    for n in range(13):
        client.post("/assets", data={"name": f"Asset {n}", "amount": "1"})
    html = _other_assets(client)

    assert re.search(r"data-pager-range>\s*1–10 of 13\s*<", html)
    assert re.findall(r'data-page="(\d+)"', html) == ["1", "2"]
    assert len(re.findall(r"<tr data-row", html)) == 13
    assert not re.search(r'data-page="next"\s+disabled', html)


def test_single_page_disables_both_arrows(client: TestClient) -> None:
    client.post("/assets", data={"name": "Only", "amount": "1"})
    html = _other_assets(client)

    assert re.findall(r'data-page="(\d+)"', html) == ["1"]
    assert re.search(r'data-page="prev"\s+disabled', html)
    assert re.search(r'data-page="next"\s+disabled', html)


def test_expense_rows_and_chips(client: TestClient) -> None:
    bank = _create_channel(client, "BPI", "Traditional Bank")
    _create_channel(client, "Unused")
    client.post(
        "/expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Rent",
            "amount": "150.75",
            "channel_id": bank,
            "due_day": "5",
        },
    )

    html = client.get("/expenses").text

    channel_row = _row(_section(html, "channels"), "BPI")
    assert 'data-f-type="Traditional Bank"' in channel_row
    assert 'data-f-balance="0' in channel_row
    # Type chips come from the app's channel type list, used or not.
    assert 'data-filter-value="Time Deposit"' in _section(html, "channels")

    expenses = _section(html, "expenses")
    row = _row(expenses, "Rent")
    for attribute in (
        f'data-f-channel="{bank}"',
        'data-f-category="none"',
        'data-f-status="active"',
        'data-f-payment="unpaid"',
        'data-f-due-day="5"',
        'data-f-amount="150.75',
    ):
        assert attribute in row
    # Channel chips only offer channels the rows use.
    assert re.findall(r'data-filter-value="(\d+)"', expenses) == [bank, payout_id()]
    assert 'data-filter-field="payout"' in expenses


@pytest.mark.usefixtures("september_2026")
def test_category_and_one_time_rows(client: TestClient) -> None:
    bank = _create_channel(client, "BPI")
    client.post("/expense-categories", data={"name": "Housing", "color": "#000000"})
    client.post(
        "/one-time-expenses",
        data={
            "payout_template_id": payout_id(),
            "name": "Vet Visit",
            "amount": "1500",
            "channel_id": bank,
            "date": "2026-09-10",
        },
    )

    html = client.get("/expenses").text

    assert 'data-f-used="unused"' in _row(_section(html, "categories"), "Housing")
    one_time = _section(html, "one-time")
    assert 'data-f-month="2026-09"' in _row(one_time, "Vet Visit")
    assert 'data-filter-value="2026-09"' in one_time
    assert "September 2026" in one_time


def test_goal_credit_and_asset_rows(client: TestClient) -> None:
    client.post("/goals", data={"name": "Laptop", "target": "2000", "months": "6"})
    client.post("/credit", data={"name": "Maya Black", "limit": "1000", "used": "250"})
    client.post("/assets", data={"name": "BPI IMI", "amount": "1000"})

    goal = _row(client.get("/goals").text, "Laptop")
    assert 'data-f-channel="none"' in goal
    assert 'data-f-round-up="off"' in goal
    assert 'data-f-months="6"' in goal
    assert 'data-f-utilization="25"' in _row(client.get("/credit").text, "Maya Black")
    assets = client.get("/assets").text
    assert 'data-f-channel="none"' in _row(assets, "BPI IMI")
    assert 'data-filter-value="none"' in assets


def test_only_delete_buttons_hover_red(client: TestClient) -> None:
    client.post("/assets", data={"name": "BPI IMI", "amount": "1000"})
    html = client.get("/assets").text

    assert re.search(r'class="icon-btn icon-btn-danger"\s+title="Delete"', html)
    base = _CSS.split(".icon-btn {", 1)[1].split("}", 1)[0]
    assert "hover:bg-paper-dim" in base
    assert "rust" not in base
    assert "hover:bg-rust-soft" in _CSS.split(".icon-btn-danger {", 1)[1].split("}", 1)[0]


def test_css_has_shared_focus_ring_widths_and_hidden_rows() -> None:
    assert ":focus-visible {\n    outline: 2px solid var(--color-accent);" in _CSS
    assert "col.col-name-wide {" in _CSS
    assert ".list-row-hidden {\n  display: none !important;" in _CSS


@pytest.mark.parametrize("list_id", ["payouts", "expenses", "one-time"])
def test_locked_section_keeps_list_controls_usable(client: TestClient, list_id: str) -> None:
    """With no channel or payout yet, only the parts are dimmed: a dimmed
    wrapper would also block the pager and the filter button and dialog."""
    html = client.get("/expenses").text

    opening = re.search(rf'<div class="section[^>]*data-list="{list_id}"', html)
    assert opening is not None
    assert "pointer-events-none" not in opening.group(0)
    assert "locked" not in opening.group(0)

    section = _section(html, list_id)
    assert "table-wrap table-locked" in section
    assert "pointer-events-none" not in section
    for control in ("data-pager", "data-filter-open", "data-filter-dialog"):
        for tag in re.findall(rf"<[^>]*{control}[^>]*>", section):
            assert "locked" not in tag


def test_toggled_view_elements_do_not_use_inline_flex() -> None:
    """`inline-flex` outranks `hidden`, so such a view label stays visible while editing."""
    for template in Path("app/templates").rglob("*.html"):
        for classes in re.findall(r'class="(view-[^"]*)"', template.read_text(encoding="utf-8")):
            assert "inline-flex" not in classes, f"{template}: {classes}"


def test_cashflow_month_arrows_are_sized(client: TestClient) -> None:
    page = client.get("/cashflow").text

    arrows = re.findall(r'aria-label="(?:Previous|Next) month".*?<svg([^>]*)>', page, re.S)
    assert len(arrows) == 4  # beside the title on a phone, by the tabs otherwise
    assert all('class="w-3.5 h-3.5"' in attrs for attrs in arrows)
