import re

from fastapi.testclient import TestClient

from app import crud, models, schemas
from tests.conftest import TEST_USER_ID, TestingSessionLocal


def _create_channel(client: TestClient, name: str, color: str = "#8a8a8a") -> str:
    create = client.post("/channels", data={"name": name, "color": color})
    match = re.search(rf'value="{re.escape(name)}">.*?/channels/(\d+)"', create.text, re.DOTALL)
    assert match is not None
    return match.group(1)


def test_create_channel_appears_on_page(client: TestClient) -> None:
    response = client.post("/channels", data={"name": "BPI", "color": "#B8122B"})
    assert response.status_code == 200
    assert "BPI" in response.text


def test_create_channel_rejects_whitespace_only_name(client: TestClient) -> None:
    response = client.post("/channels", data={"name": "   ", "color": "#8a8a8a"})
    assert response.status_code == 422


def test_update_channel_rejects_whitespace_only_name(client: TestClient) -> None:
    create = client.post("/channels", data={"name": "Maya", "color": "#0FA968"})
    match = re.search(r'/channels/(\d+)"', create.text)
    assert match is not None
    channel_id = match.group(1)

    response = client.patch(f"/channels/{channel_id}", data={"name": "   ", "color": "#0FA968"})
    assert response.status_code == 422


def test_update_channel_renames_it(client: TestClient) -> None:
    create = client.post("/channels", data={"name": "Maya", "color": "#0FA968"})
    assert "Maya" in create.text

    import re

    match = re.search(r'/channels/(\d+)"', create.text)
    assert match is not None
    channel_id = match.group(1)

    response = client.patch(
        f"/channels/{channel_id}", data={"name": "Maya Savings", "color": "#0FA968"}
    )
    assert response.status_code == 200
    assert "Maya Savings" in response.text


def test_delete_channel(client: TestClient) -> None:
    create = client.post("/channels", data={"name": "Temp Channel", "color": "#8a8a8a"})
    import re

    match = re.search(r'/channels/(\d+)"', create.text)
    assert match is not None
    channel_id = match.group(1)

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 200
    assert "Temp Channel" not in response.text


def test_delete_channel_in_use_by_payout_template_is_rejected(client: TestClient) -> None:
    import re

    create = client.post("/channels", data={"name": "BDO", "color": "#8a8a8a"})
    match = re.search(r'/channels/(\d+)"', create.text)
    assert match is not None
    channel_id = match.group(1)

    client.post(
        "/payout-templates",
        data={"income_amount": "1000", "receiving_channel_id": channel_id, "payout_day": "15"},
    )

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


def test_delete_channel_in_use_by_goal_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "GCash")
    client.post(
        "/goals",
        data={"name": "CAR DP", "target": "100000", "months": "6", "channel_id": channel_id},
    )

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


def test_delete_channel_in_use_by_credit_line_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI Credit")
    client.post(
        "/credit",
        data={"name": "BPI Card", "limit": "50000", "used": "0", "channel_id": channel_id},
    )

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


def test_delete_channel_in_use_by_asset_is_rejected(client: TestClient) -> None:
    channel_id = _create_channel(client, "Time Deposit")
    client.post(
        "/assets", data={"name": "Emergency Fund", "amount": "10000", "channel_id": channel_id}
    )

    response = client.delete(f"/channels/{channel_id}")
    assert response.status_code == 409
    assert "still used" in response.json()["detail"]


def _create_payout_template(client: TestClient, channel_id: str) -> str:
    response = client.post(
        "/payout-templates",
        data={"income_amount": "0", "receiving_channel_id": channel_id, "payout_day": "15"},
    )
    match = re.search(r"/payout-templates/(\d+)", response.text)
    assert match is not None
    return match.group(1)


def _cash_flow_month_id(client: TestClient) -> str:
    response = client.get("/cashflow")
    match = re.search(r'data-cash-flow-month-id="(\d+)"', response.text)
    assert match is not None
    return match.group(1)


def test_channel_starts_unplaced_and_can_be_placed_then_repositioned(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_payout_template(client, channel_id)
    cash_flow_month_id = _cash_flow_month_id(client)

    # Not placed yet -> no canvas node, just a toolbox entry.
    before = client.get("/cashflow")
    assert f'data-position-url="/channels/{channel_id}/placement"' not in before.text
    assert "BPI" in before.text

    place = client.post(
        f"/channels/{channel_id}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "10", "y": "20"},
    )
    assert place.status_code == 200
    assert 'data-x="10.0"' in place.text
    assert 'data-y="20.0"' in place.text

    reposition = client.patch(
        f"/channels/{channel_id}/placement",
        json={"cash_flow_month_id": int(cash_flow_month_id), "x": 123.5, "y": 45.0},
    )
    assert reposition.status_code == 204

    page = client.get("/cashflow")
    assert 'data-x="123.5"' in page.text
    assert 'data-y="45.0"' in page.text


def test_channel_presets_render_on_expenses_page(client: TestClient) -> None:
    response = client.get("/expenses")
    assert response.status_code == 200
    assert "GCash" in response.text
    assert "BDO" in response.text
    assert "applyChannelPreset(" in response.text


def _png_bytes() -> bytes:
    # Valid 1x1 transparent PNG.
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6360606060000000050001a5f6454000000000"
        "49454e44ae426082"
    )


def _gif_bytes() -> bytes:
    # Valid 1x1 transparent GIF.
    return bytes.fromhex(
        "4749463839610100010081000000000000000000000000000021f904010000"
        "00002c000000000100010000080400010404003b"
    )


def test_upload_channel_logo_is_served_and_replaces_badge_initials(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("logo.png", _png_bytes(), "image/png")},
    )
    assert upload.status_code == 200
    assert f'src="/channels/{channel_id}/logo"' in upload.text

    logo = client.get(f"/channels/{channel_id}/logo")
    assert logo.status_code == 200
    assert logo.headers["content-type"] == "image/png"
    assert logo.content == _png_bytes()


def test_upload_channel_logo_rejects_non_image_files(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("evil.txt", b"not an image", "text/plain")},
    )
    assert upload.status_code == 400


def test_upload_channel_logo_rejects_non_image_bytes_disguised_with_an_image_content_type(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("evil.png", b"not actually a png", "image/png")},
    )
    assert upload.status_code == 400


def test_upload_channel_logo_rejects_a_truncated_png_header(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    # Correct PNG magic bytes, but the rest of the file is garbage/truncated
    # -- Pillow raises SyntaxError for this case, not UnidentifiedImageError.
    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("logo.png", _png_bytes()[:20] + b"garbage", "image/png")},
    )
    assert upload.status_code == 400


def test_upload_channel_logo_is_served_using_its_real_type_not_the_claimed_header(
    client: TestClient,
) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    # A real GIF uploaded with a spoofed `image/png` Content-Type header:
    # the stored/served mimetype must come from sniffing the actual bytes.
    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("logo.png", _gif_bytes(), "image/png")},
    )
    assert upload.status_code == 200

    logo = client.get(f"/channels/{channel_id}/logo")
    assert logo.status_code == 200
    assert logo.headers["content-type"] == "image/gif"
    assert logo.content == _gif_bytes()


def test_channel_logo_response_has_nosniff_header(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("logo.png", _png_bytes(), "image/png")},
    )

    logo = client.get(f"/channels/{channel_id}/logo")
    assert logo.headers["x-content-type-options"] == "nosniff"


def test_remove_channel_logo_falls_back_to_initials(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"logo": ("logo.png", _png_bytes(), "image/png")},
    )

    removed = client.delete(f"/channels/{channel_id}/logo")
    assert removed.status_code == 200
    assert f'src="/channels/{channel_id}/logo"' not in removed.text

    logo = client.get(f"/channels/{channel_id}/logo")
    assert logo.status_code == 404


def test_qr_button_absent_until_a_qr_code_is_uploaded(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")
    page = client.get("/expenses")
    assert f'data-qr-url="/channels/{channel_id}/qr"' not in page.text

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )
    assert upload.status_code == 200
    assert f'data-qr-url="/channels/{channel_id}/qr"' in upload.text


def test_upload_channel_qr_is_served_and_can_be_replaced(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )
    assert upload.status_code == 200

    qr = client.get(f"/channels/{channel_id}/qr")
    assert qr.status_code == 200
    assert qr.headers["content-type"] == "image/png"
    assert qr.content == _png_bytes()

    replaced = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.gif", _gif_bytes(), "image/gif")},
    )
    assert replaced.status_code == 200

    qr = client.get(f"/channels/{channel_id}/qr")
    assert qr.status_code == 200
    assert qr.headers["content-type"] == "image/gif"
    assert qr.content == _gif_bytes()


def test_channel_qr_response_is_private_no_store_and_nosniff(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )

    qr = client.get(f"/channels/{channel_id}/qr")
    assert qr.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in qr.headers["cache-control"]


def test_upload_channel_qr_rejects_non_image_files(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("evil.txt", b"not an image", "text/plain")},
    )
    assert upload.status_code == 400


def test_upload_channel_qr_rejects_oversized_files(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")

    oversized = _png_bytes() + bytes(1024 * 1024)
    upload = client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.png", oversized, "image/png")},
    )
    assert upload.status_code == 400


def test_remove_channel_qr(client: TestClient) -> None:
    channel_id = _create_channel(client, "Custom Wallet")
    client.patch(
        f"/channels/{channel_id}",
        data={"name": "Custom Wallet", "color": "#8a8a8a"},
        files={"qr": ("qr.png", _png_bytes(), "image/png")},
    )

    removed = client.delete(f"/channels/{channel_id}/qr")
    assert removed.status_code == 200
    assert f'data-qr-url="/channels/{channel_id}/qr"' not in removed.text

    qr = client.get(f"/channels/{channel_id}/qr")
    assert qr.status_code == 404


def test_another_user_cannot_fetch_or_delete_channel_qr(client: TestClient) -> None:
    db = TestingSessionLocal()
    try:
        other_user_id = TEST_USER_ID + 1
        db.add(models.User(id=other_user_id, email="other@example.com"))
        db.commit()
        other_channel = crud.create_channel(
            db, schemas.ChannelCreate(name="Someone Else's Wallet"), other_user_id
        )
        crud.set_channel_qr(db, other_channel.id, _png_bytes(), "image/png", other_user_id)
        other_channel_id = other_channel.id
    finally:
        db.close()

    get_response = client.get(f"/channels/{other_channel_id}/qr")
    assert get_response.status_code == 404

    delete_response = client.delete(f"/channels/{other_channel_id}/qr")
    assert delete_response.status_code == 200  # renders the caller's own page, no-op otherwise

    db = TestingSessionLocal()
    try:
        untouched = db.get(models.Channel, other_channel_id)
        assert untouched is not None
        assert untouched.qr_data == _png_bytes()
    finally:
        db.close()


def test_remove_channel_placement_returns_it_to_the_toolbox(client: TestClient) -> None:
    channel_id = _create_channel(client, "BPI")
    _create_payout_template(client, channel_id)
    cash_flow_month_id = _cash_flow_month_id(client)
    client.post(
        f"/channels/{channel_id}/placement",
        data={"cash_flow_month_id": cash_flow_month_id, "x": "10", "y": "20"},
    )

    removed = client.delete(
        f"/channels/{channel_id}/placement?cash_flow_month_id={cash_flow_month_id}"
    )
    assert removed.status_code == 200
    assert f'data-position-url="/channels/{channel_id}/placement"' not in removed.text
    assert "BPI" in removed.text


def test_channels_filter_by_name_keeps_dropdowns_intact(client: TestClient) -> None:
    """Regression test for #219: search narrows the Channels table itself,
    but the same channels list also populates channel_id/receiving_channel_id
    <select> dropdowns all over the Expenses page -- those must stay
    unfiltered or expense/cycle/transfer forms would silently lose options."""
    bpi_id = _create_channel(client, "BPI")
    gcash_id = _create_channel(client, "GCash")

    filtered = client.get("/channels", params={"q": "bpi"}, headers={"HX-Request": "true"})
    assert filtered.status_code == 200
    assert f"view-channel-{bpi_id}" in filtered.text
    assert f"view-channel-{gcash_id}" not in filtered.text
    # GCash is filtered out of the table but must still appear as a
    # dropdown option elsewhere on the page.
    assert f'value="{gcash_id}"' in filtered.text
