"""The nav-bar loading skeletons must mirror the pages they stand in for (#275)."""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import models
from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.main import app
from tests.conftest import payout_id

VOID = {"br", "col", "hr", "img", "input", "link", "meta", "source"}
ROUTES = [
    "/",
    "/expenses",
    "/cashflow",
    "/goals",
    "/credit",
    "/assets",
    "/calendar",
    "/account",
    "/admin",
]


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    children: list["Node | str"] = field(default_factory=list)

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    def walk(self) -> list["Node"]:
        found = [self]
        for child in self.children:
            if isinstance(child, Node):
                found += child.walk()
        return found

    def by_class(self, name: str) -> list["Node"]:
        return [node for node in self.walk() if name in node.classes]

    def by_tag(self, name: str) -> list["Node"]:
        return [node for node in self.walk() if node.tag == name]

    def text(self) -> str:
        parts = [c if isinstance(c, str) else c.text() for c in self.children]
        return " ".join(" ".join(parts).split())


class Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.root = Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack[-1].children.append(Node(tag, {key: value or "" for key, value in attrs}))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def _page_and_skeleton(client: TestClient, path: str) -> tuple[Node, Node]:
    tree = Tree()
    tree.feed(client.get(path).text)
    nodes = tree.root.walk()
    page = next(n for n in nodes if n.attrs.get("id") == "page-content")
    skeleton = next(n for n in nodes if n.attrs.get("data-skel-route") == path)
    return page, skeleton


def _section_title(title: Node) -> str:
    """The static words of a section heading: its own text plus its first
    span's, without the count pill or ordinals, which are data."""
    spans = [
        c
        for c in title.children
        if isinstance(c, Node) and c.tag == "span" and not {"pill", "skel-bar"} & set(c.classes)
    ]
    parts: list[str] = []
    for child in title.children:
        if isinstance(child, str):
            parts.append(child)
        elif spans and child is spans[0] and "filter-btn" not in child.classes:
            parts += [
                c if isinstance(c, str) else c.text()
                for c in child.children
                if isinstance(c, str) or not {"pill", "skel-bar"} & set(c.classes)
            ]
    return " ".join(re.sub(r"\d+(st|nd|rd|th)\b", "", " ".join(parts)).split())


def _shape(root: Node) -> dict[str, object]:
    return {
        # The first child is the text; the rest is the info icon and tooltip.
        "title": [str(n.children[0]).strip() for n in root.by_class("page-title")],
        "sections": [_section_title(n) for n in root.by_class("section-title")],
        "tables": [
            (
                table.classes,
                [col.classes for col in table.by_tag("col")],
                [th.text() for th in table.by_tag("th")],
            )
            for table in root.by_tag("table")
        ],
        "filters": len(root.by_class("filter-btn")),
        "pagers": len(root.by_class("pager")),
        "add_buttons": [n.text() for n in root.by_class("add-btn") if n.text().startswith("+ Add")],
        "cards": [n.text() for n in root.by_class("card-label")],
    }


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real get_current_user leaves the user on request.state, which is what
    base.html reads; the suite's override doesn't."""
    override = app.dependency_overrides[get_current_user]

    def with_state(request: Request, db: Session = Depends(get_db)) -> models.User:
        user: models.User = override(db)
        request.state.user = user
        return user

    monkeypatch.setitem(app.dependency_overrides, get_current_user, with_state)


@pytest.fixture
def seeded(client: TestClient, signed_in: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Enough data for every conditional section to render, as an admin."""
    monkeypatch.setattr(settings, "admin_emails", "test@example.com")
    client.post("/channels", data={"name": "Bank", "color": "#123456"})
    client.post(
        "/payout-templates",
        data={"payout_day": "28", "income_amount": "500", "receiving_channel_id": "1"},
    )
    payout = payout_id()
    client.post(
        "/expenses",
        data={"name": "Rent", "amount": "100", "channel_id": "1", "payout_template_id": payout},
    )


@pytest.mark.parametrize("path", [route for route in ROUTES if route != "/admin"])
def test_skeleton_matches_its_page(client: TestClient, seeded: None, path: str) -> None:
    page, skeleton = _page_and_skeleton(client, path)
    expected = _shape(page)
    actual = _shape(skeleton)

    if path == "/cashflow":
        # One board per payout on the page; the skeleton can't know how many.
        expected["sections"] = sorted(set(expected["sections"]))  # type: ignore[call-overload]
        actual["sections"] = sorted(set(actual["sections"]))  # type: ignore[call-overload]
    if path == "/calendar":
        # The day detail's heading is the selected date.
        assert len(actual["sections"]) == len(expected["sections"])  # type: ignore[arg-type]
        del actual["sections"], expected["sections"]

    assert actual == expected


def test_admin_skeleton_matches_its_page(client: TestClient, seeded: None) -> None:
    page, skeleton = _page_and_skeleton(client, "/admin")
    expected = _shape(page)
    actual = _shape(skeleton)

    # With nothing orphaned the page shows an empty state instead of a table.
    assert actual["title"] == expected["title"]
    assert actual["sections"] == expected["sections"]
    assert actual["cards"] == expected["cards"]
    assert actual["tables"][: len(expected["tables"])] == expected["tables"]  # type: ignore[index, arg-type]


def test_admin_skeleton_only_sent_to_admins(
    client: TestClient, signed_in: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "admin_emails", "someone-else@example.com")

    assert 'data-skel-route="/admin"' not in client.get("/").text


def test_expenses_skeleton_has_all_five_tables(client: TestClient) -> None:
    _, skeleton = _page_and_skeleton(client, "/expenses")

    assert [_section_title(n) for n in skeleton.by_class("section-title")] == [
        "Channels",
        "Recurring payouts",
        "Categories",
        "Recurring expenses",
        "One-time expenses",
    ]
    assert len(skeleton.by_tag("table")) == 5


@pytest.mark.parametrize("path", ROUTES)
def test_skeletons_add_nothing_interactive(client: TestClient, seeded: None, path: str) -> None:
    """They sit on every full page load beside the real page, so they can't
    repeat its ids, take focus or be picked up by the page scripts."""
    _, skeleton = _page_and_skeleton(client, path)

    for node in skeleton.walk():
        assert node.tag not in {"a", "button", "input", "select", "textarea", "form", "details"}
        assert not {"id", "data-list", "tabindex"} & node.attrs.keys()
        assert "canvas" not in node.classes


def test_shimmer_stops_under_reduced_motion() -> None:
    css = Path("app/static/css/input.css").read_text(encoding="utf-8")
    animated = css.index("animation: skel-shimmer")
    guard = css.rindex("@media", 0, animated)

    assert css[guard:].startswith("@media (prefers-reduced-motion: no-preference)")
    assert css.count("animation: skel-shimmer") == 1
