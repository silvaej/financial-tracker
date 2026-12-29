"""The phone layout of the Expenses lists (#276): segments and bills by payout.

Showing one segment at a time happens in app/static/js/list-tools.js, so these
assert on the markup it and the phone styles read.
"""

import re

from fastapi.testclient import TestClient

from app import models
from tests.conftest import TEST_USER_ID, TestingSessionLocal

SEGMENTS = ["bills", "one-time", "payouts", "channels", "categories"]


def _channel(client: TestClient) -> None:
    client.post("/channels", data={"name": "Bank", "color": "#123456"})


def _payout(client: TestClient, day: str) -> str:
    client.patch("/payout-templates/count", data={"payouts_per_month": "3"})
    html = client.post(
        "/payout-templates",
        data={"payout_day": day, "income_amount": "500", "receiving_channel_id": "1"},
    ).text
    return str(max(int(i) for i in re.findall(r'hx-delete="/payout-templates/(\d+)"', html)))


def _bill(client: TestClient, name: str, amount: str, payout: str) -> str:
    return client.post(
        "/expenses",
        data={"name": name, "amount": amount, "channel_id": "1", "payout_template_id": payout},
    ).text


def _bill_rows(html: str) -> list[str]:
    return re.findall(r'class="row-card row-bill".*?data-f-name="([^"]*)"', html, re.DOTALL)


def _group_heads(html: str) -> list[str]:
    heads = re.findall(r'<tr class="group-head".*?</tr>', html, re.DOTALL)
    return [" ".join(re.sub(r"<[^>]+>", " ", head).split()) for head in heads]


def test_bills_are_grouped_and_ordered_by_payout_day(client: TestClient) -> None:
    _channel(client)
    late = _payout(client, "30")
    early = _payout(client, "5")
    _bill(client, "Rent", "100", late)
    _bill(client, "Power", "20", early)
    _bill(client, "Water", "5", late)
    html = _bill(client, "Phone", "7", early)

    assert _bill_rows(html) == ["Power", "Phone", "Rent", "Water"]
    # Today is the 20th, so the phone lists the 30th's bills first.
    assert re.findall(r'data-order="(\d+)"', html) == ["3", "4", "1", "2"]
    heads = _group_heads(html)
    assert len(heads) == 2
    assert heads[0].startswith("5th payout")
    assert heads[0].endswith("27.00")
    assert heads[1].startswith("30th payout")
    assert heads[1].endswith("105.00")


def test_group_total_covers_every_page_and_leaves_out_paused_bills(client: TestClient) -> None:
    _channel(client)
    payout = _payout(client, "15")
    for number in range(12):
        _bill(client, f"Bill {number}", "10", payout)
    first = re.search(r'hx-patch="/expenses/(\d+)/active"', client.get("/expenses").text)
    assert first is not None

    html = client.patch(f"/expenses/{first[1]}/active", data={"active": "false"}).text

    [head] = _group_heads(html)
    assert "Active total, 1 paused left out" in head
    assert head.endswith("110.00")
    assert '<span class="pill pill-gold">Paused</span>' in html


def test_each_list_sits_behind_its_segment(client: TestClient) -> None:
    html = client.get("/expenses").text
    page = html.split('id="expenses-page"', 1)[1].split('id="page-skeleton-overlay"', 1)[0]

    assert re.findall(r'data-segment="([\w-]+)"', page) == SEGMENTS
    panels = re.findall(r'<div class="section[^>]*?data-segment-panel="([\w-]+)"', page)
    assert sorted(panels) == sorted(SEGMENTS)
    bars = re.findall(r'<div class="add-bar"\s+data-segment-group="expenses"', page)
    assert len(bars) == len(SEGMENTS)


def test_setup_opens_on_the_segment_its_step_is_about(client: TestClient) -> None:
    db = TestingSessionLocal()
    user = db.get(models.User, TEST_USER_ID)
    assert user is not None
    user.onboarding_completed_at = None
    db.commit()
    db.close()

    def opened(html: str) -> str:
        found = re.search(r'data-segment-default="([\w-]+)"', html)
        assert found is not None
        pressed = re.findall(r'data-segment="([\w-]+)"\s+aria-pressed="true"', html)
        assert pressed == [found[1]]
        return found[1]

    assert opened(client.get("/expenses").text) == "channels"
    _channel(client)
    assert opened(client.get("/expenses").text) == "payouts"
    payout = _payout(client, "15")
    assert opened(client.get("/expenses").text) == "bills"
    assert "data-segment-default" not in _bill(client, "Rent", "100", payout)
