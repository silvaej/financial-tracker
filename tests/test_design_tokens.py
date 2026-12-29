import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import crud

_CSS = Path("app/static/css/input.css").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("color", "expected"),
    [
        ("#000000", True),
        ("#ffffff", False),
        ("#003DA5", True),
        ("#C8102E", True),
        ("#00D66F", False),
        ("#FDB913", False),
        # Grays either side of the 4.5:1 boundary against white.
        ("#767676", True),
        ("#777777", False),
        # Unmeasurable values keep the default white.
        ("", True),
        ("red", True),
    ],
)
def test_badge_text_is_white(color: str, expected: bool) -> None:
    assert crud.badge_text_is_white(color) is expected


@pytest.mark.parametrize(
    ("color", "text_class"), [("#003DA5", "text-white"), ("#FDB913", "text-black")]
)
def test_channel_badge_initials_color_follows_channel_color(
    client: TestClient, color: str, text_class: str
) -> None:
    response = client.post("/channels", data={"name": "My Bank", "color": color})

    badge = re.search(
        rf'<span class="badge badge-\w+ (text-\w+)"\s+style="background: {color}">MB<',
        response.text,
    )
    assert badge is not None
    assert badge.group(1) == text_class


@pytest.mark.parametrize("palette", crud.PALETTE_OPTIONS, ids=lambda p: p["key"])
def test_palette_preview_colors_match_stylesheet(palette: dict[str, str]) -> None:
    # The first block naming a palette is its light theme; Ledger is @theme.
    selector = "@theme" if palette["key"] == "ledger" else f':root[data-palette="{palette["key"]}"]'
    block = _CSS.split(f"{selector} {{", 1)[1].split("}", 1)[0]
    for token in ("accent", "gold", "rust"):
        assert f"--color-{token}: {palette[token]};" in block
