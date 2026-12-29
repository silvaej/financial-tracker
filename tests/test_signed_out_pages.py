import pytest
from fastapi.testclient import TestClient

from app import crud


@pytest.mark.parametrize("path", ["/login", "/signup", "/terms"])
def test_signed_out_page_applies_saved_appearance_before_stylesheet(
    client: TestClient, path: str
) -> None:
    page = client.get(path).text

    assert '<html lang="en" data-palette="ledger">' in page
    for key in crud.PALETTE_KEYS:
        assert f'"{key}"' in page
    assert page.index('localStorage.getItem("theme")') < page.index("css/style.css")
    assert page.index('localStorage.getItem("palette")') < page.index("css/style.css")


@pytest.mark.parametrize("path", ["/login", "/signup"])
def test_sign_in_and_sign_up_show_the_form_alone_with_provider_logos(
    client: TestClient, path: str
) -> None:
    page = client.get(path).text

    assert "Ledger preview" not in page
    assert page.count('aria-hidden="true">') == 2
    assert "Continue with Google" in page
    assert "Continue with GitHub" in page
