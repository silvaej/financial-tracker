import codecs
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.templating import templates


def test_root_renders_overview(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert 'id="overview-page"' in response.text


def test_expenses_has_its_own_route(client: TestClient) -> None:
    response = client.get("/expenses")
    assert response.status_code == 200
    assert 'id="expenses-page"' in response.text


def test_boosted_nav_request_returns_fragment_only(client: TestClient) -> None:
    response = client.get("/goals", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert 'id="goals-page"' in response.text
    assert "<html" not in response.text
    assert 'id="rail"' not in response.text


def test_plain_request_returns_full_page(client: TestClient) -> None:
    response = client.get("/goals")
    assert response.status_code == 200
    assert 'id="goals-page"' in response.text
    assert "<html" in response.text
    assert 'id="rail"' in response.text


def test_boosted_account_request_returns_fragment_only(client: TestClient) -> None:
    response = client.get("/account", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert 'id="account-page"' in response.text
    assert "<html" not in response.text
    assert "<nav" not in response.text


def test_plain_account_request_returns_full_page(client: TestClient) -> None:
    response = client.get("/account")
    assert response.status_code == 200
    assert 'id="account-page"' in response.text
    assert "<html" in response.text
    assert 'id="rail"' in response.text


def test_rail_nav_items_have_accessible_names(client: TestClient) -> None:
    """Regression test for #76: the rail's .tab-label spans are hidden via
    JS while the rail is collapsed, so each nav item/theme-toggle/logout
    button needs its own aria-label to keep an accessible name regardless of
    collapsed state."""
    response = client.get("/")
    text = response.text

    for label in ("Overview", "Expenses", "Cash Flow", "Goals", "Credit", "Assets", "Account"):
        assert f'aria-label="{label}"' in text
    assert 'aria-label="Dark mode"' in text
    assert 'aria-label="Log out"' in text


def test_form_fields_have_accessible_names(client: TestClient) -> None:
    """Regression test for #78: every form field's 'label' was a styled
    <span> positioned near the input with no programmatic association at
    all (grep -rn '<label for=' app/templates returned zero matches).
    Account page fields now use real <label for>; table/add-row fields
    (which already show their label via the column <th>/data-label) use
    aria-label instead, since a second visible label there would be
    redundant -- spot-check a representative field on each affected page."""
    account = client.get("/account").text
    assert 'for="display_name"' in account
    assert 'for="currency_code"' in account
    assert 'for="timezone"' in account

    expenses = client.get("/expenses").text
    assert 'aria-label="Channel name"' in expenses
    assert 'aria-label="Payout day"' in expenses
    assert 'aria-label="Expense name"' in expenses

    assert 'aria-label="Asset name"' in client.get("/assets").text
    assert 'aria-label="Credit line name"' in client.get("/credit").text
    assert 'aria-label="Goal name"' in client.get("/goals").text


def test_confirm_and_alert_modals_have_dialog_semantics(client: TestClient) -> None:
    """Regression test for #77: the confirm/alert modals -- used for every
    destructive-delete confirmation and error alert app-wide -- previously
    had no role=dialog/aria-modal at all."""
    text = client.get("/").text

    assert 'id="confirm-modal-message"' in text
    assert 'role="dialog"' in text
    assert 'aria-modal="true"' in text
    assert 'aria-describedby="confirm-modal-message"' in text
    assert 'aria-describedby="alert-modal-message"' in text


def test_unmatched_route_renders_custom_404_page(client: TestClient) -> None:
    """Regression test for #169: a plain navigation to an unmatched route
    (single- or multi-segment) gets the app's own styled not-found page
    with a real 404 status, not FastAPI's raw unstyled JSON error."""
    response = client.get("/nonsense")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "Page not found" in response.text
    assert 'id="rail"' in response.text

    multi_segment = client.get("/nonsense/deeply/nested")
    assert multi_segment.status_code == 404
    assert "Page not found" in multi_segment.text


def test_boosted_unmatched_route_returns_fragment_with_200(client: TestClient) -> None:
    """Regression test for #169: htmx doesn't swap non-2xx responses, so a
    boosted nav click to an unmatched route must get a 200 fragment (no
    <html>/<nav>) for #page-content to actually receive it, instead of
    falling through to the generic error-toast path."""
    response = client.get("/nonsense", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "Page not found" in response.text
    assert "<html" not in response.text
    assert 'id="rail"' not in response.text


def test_app_raised_404_is_not_swallowed_by_the_not_found_page(client: TestClient) -> None:
    """Regression test for #169: the custom 404 page must only kick in for
    genuinely unmatched routes -- an HTTPException(404) raised by a matched
    route's own handler (ownership checks, missing avatar/logo, admin
    gating, ...) needs to keep returning its specific JSON `detail` so
    base.html's global htmx:responseError toast still shows a meaningful
    message instead of a generic 'page not found' fragment."""
    response = client.patch("/expenses/999999/paid", data={"paid": "on"})
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert "Page not found" not in response.text


def test_favicon_served_and_linked_on_every_page(client: TestClient) -> None:
    """Regression test for #132: there was previously no favicon/apple-touch-
    icon <link> anywhere, on either the authenticated app shell or the
    standalone login/signup pages."""
    favicon = client.get("/static/favicon.svg")
    assert favicon.status_code == 200
    assert favicon.headers["content-type"].startswith("image/svg+xml")

    for path in ("/", "/login", "/signup"):
        text = client.get(path).text
        assert 'rel="icon"' in text
        assert "static/favicon.svg" in text
        assert 'rel="apple-touch-icon"' in text


def test_page_skeleton_overlay_present_on_full_page_load(client: TestClient) -> None:
    """Regression test for #247: the nav-bar navigation skeleton overlay
    (shown by base.html's click handler if a boosted nav request takes
    longer than 120ms) must always be in the DOM on a full page load --
    one block per top-level route plus a generic fallback -- but must
    never leak into a boosted fragment response, since it lives in
    base.html (outside #page-content) and htmx only ever swaps the
    fragment into #page-content."""
    text = client.get("/").text
    assert 'id="page-skeleton-overlay"' in text
    assert 'id="page-shell"' in text

    routes = ("/", "/expenses", "/cashflow", "/goals", "/credit", "/assets", "/calendar")
    for route in routes + ("/account", "_fallback"):
        assert f'data-skel-route="{route}"' in text

    boosted = client.get("/", headers={"HX-Request": "true"}).text
    assert "page-skeleton-overlay" not in boosted
    assert "data-skel-route" not in boosted


def test_page_content_has_hx_history_elt(client: TestClient) -> None:
    """Regression test for #257: without hx-history-elt, htmx's Back/Forward
    history restore snapshots/restores the whole <body>, recreating every
    element in it -- including the nav skeleton overlay, the More sheet, and
    the confirm/alert/delete/reset modals in base.html -- as new DOM nodes,
    silently detaching the references base.html's script cached once at page
    load and breaking all of those features for the rest of the tab's
    session. Scoping history to #page-content (already what every boosted
    nav link swaps on an ordinary click) keeps everything outside it,
    element identity included, untouched by Back/Forward."""
    text = client.get("/").text
    assert re.search(r'id="page-content"[^>]*\bhx-history-elt\b', text) is not None


def test_history_restore_listener_resyncs_active_tab(client: TestClient) -> None:
    """Regression test for #259: htmx's history-cache restore (a Back/
    Forward navigation) fires htmx:historyRestore, never htmx:afterSettle --
    confirmed by logging every afterSettle dispatch across a nav-then-Back
    round trip in a real browser, where only the forward nav produced one.
    The rail/tabbar active-item highlight (updateActiveTab()) was only
    wired to afterSettle, so it stayed on whatever page was left rather
    than the one Back/Forward actually returned to. A dedicated
    htmx:historyRestore listener, calling the same updateActiveTab(), is
    needed to keep the highlight in sync after Back/Forward too."""
    text = client.get("/").text
    assert (
        re.search(r'addEventListener\(\s*"htmx:historyRestore"[\s\S]*?updateActiveTab\(\)', text)
        is not None
    )


def _more_button_classes(html: str) -> list[str]:
    match = re.search(r'id="more-tab-btn"\s+class="([^"]*)"', html)
    assert match is not None
    return match[1].split()


@pytest.mark.parametrize("path", ["/credit", "/assets", "/calendar", "/account", "/admin"])
def test_more_tab_highlighted_on_every_page_in_its_menu(
    client: TestClient, signed_in: None, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")

    assert "tabbar-item-active" in _more_button_classes(client.get(path).text)
    assert "tabbar-item-active" not in _more_button_classes(client.get("/goals").text)


def test_layouts_meet_at_one_breakpoint() -> None:
    css = Path("app/static/css/input.css").read_text(encoding="utf-8")

    assert "640px" not in css
    assert "641px" not in css


def test_no_template_starts_with_a_bom() -> None:
    """A byte-order mark in an included template renders as a blank line above
    the page header."""
    with_bom = [
        str(path)
        for path in Path("app/templates").rglob("*.html")
        if path.read_bytes().startswith(codecs.BOM_UTF8)
    ]

    assert with_bom == []


@pytest.mark.parametrize(
    "path", ["/", "/expenses", "/cashflow", "/goals", "/credit", "/assets", "/calendar", "/account"]
)
def test_every_page_header_carries_the_wordmark(client: TestClient, path: str) -> None:
    page = client.get(path, headers={"HX-Request": "true"}).text

    head = page.split('class="page-head', 1)[1]
    assert head.count("page-head-brand") == 1
    assert '<svg class="brand-mark"' in head


@pytest.mark.parametrize("path", ["/login", "/signup", "/terms"])
def test_signed_out_pages_show_the_mark_and_the_home_screen_icon(
    client: TestClient, path: str
) -> None:
    page = client.get(path).text

    assert '<svg class="brand-mark"' in page
    assert "apple-touch-icon.png" in page


def test_rail_toggle_is_named_and_the_icons_are_served(client: TestClient) -> None:
    assert 'aria-label="Collapse menu"' in client.get("/").text
    assert "#2f56e8" in client.get("/static/favicon.svg").text
    assert client.get("/static/apple-touch-icon.png").headers["content-type"] == "image/png"


def _render(source: str) -> str:
    return templates.env.from_string('{% import "macros.html" as macros %}' + source).render()


def test_segmented_control_macro_selects_the_first_option() -> None:
    html = _render(
        '{{ macros.segmented_control("expenses", [("bills", "Bills"), ("once", "One-time")]) }}'
    )

    assert 'data-segments="expenses"' in html
    assert 'role="group"' in html
    assert re.search(r'data-segment="bills"\s+aria-pressed="true">Bills<', html)
    assert re.search(r'data-segment="once"\s+aria-pressed="false">One-time<', html)


def test_add_bar_macro() -> None:
    html = _render(
        '{{ macros.add_bar("Add goal", {"data-add": "goal"}, group="expenses", panel="bills") }}'
    )

    assert 'data-segment-group="expenses" data-segment-panel="bills"' in html
    assert re.search(r'class="add-bar-btn" data-add="goal">\+ Add goal\s*</button>', html)
    assert "data-segment" not in _render('{{ macros.add_bar("Add goal") }}')
