"""Lot-level unavailability must not look like provider-wide refusal."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
import requests

from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable
from bankrotai.connectors.lot_online import LotOnlineClient, LotOnlineClientError
from bankrotai.connectors.registry.lot_online import LotOnlineConnector
from bankrotai.services.map_auction_dates import fetch_dates

BID = "https://bidexpert.ru/bids/lot/?n=1121014"
RAD = "https://catalog.lot-online.ru/lot/111"
PRIMARY_RAD = "https://privatization.lot-online.ru/lot/details.html?lotId=200716003"


def response(code, *, url, content=b"", location=None):
    item = requests.Response()
    item.url, item.status_code, item._content = url, code, content
    if location:
        item.headers["Location"] = location
    if code == 429:
        item.headers["Retry-After"] = "120"
    return item


class Session:
    def __init__(self, *responses):
        self.headers = {}
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)


@pytest.mark.parametrize(("code", "location", "reason"), [
    (404, None, "http_404"),
    (410, None, "http_410"),
    (302, "/bids/", "exact_card_redirects_to_catalogue"),
    (301, "https://bidexpert.ru/bids", "exact_card_redirects_to_catalogue"),
])
def test_bidexpert_exact_unavailable_does_not_follow_redirect_or_retry(code, location, reason):
    session = Session(response(code, url=BID, location=location))
    with pytest.raises(ExactPublicationUnavailable) as failure:
        BidExpertClient(session=session).fetch_lot_detail("bidexpert:1121014")
    assert failure.value.reason == reason
    assert len(session.calls) == 1
    assert session.calls[0][1]["allow_redirects"] is False


@pytest.mark.parametrize("target", ["/login/", "https://other.invalid/bids/", "/bids/?captcha=1", "/bids/lot/?n=2"])
def test_bidexpert_unknown_or_access_redirect_is_not_classified_as_absent(target):
    session = Session(response(302, url=BID, location=target))
    with pytest.raises(RuntimeError, match="identity is unverified") as error:
        BidExpertClient(session=session).fetch_lot_detail("bidexpert:1121014")
    assert not isinstance(error.value, ExactPublicationUnavailable)
    assert len(session.calls) == 1


@pytest.mark.parametrize("code", [401, 403, 429, 451])
def test_bidexpert_explicit_access_status_is_preserved_and_not_retried(code):
    session = Session(response(code, url=BID))
    with pytest.raises(requests.HTTPError) as error:
        BidExpertClient(session=session).fetch_lot_detail("bidexpert:1121014")
    assert error.value.response.status_code == code
    assert len(session.calls) == 1
    if code == 429:
        assert error.value.response.headers["Retry-After"] == "120"


@pytest.mark.parametrize("code", [404, 410])
def test_rad_exact_catalogue_http_error_is_typed_but_never_a_different_product(code):
    session = Session(response(code, url=RAD))
    with pytest.raises(ExactPublicationUnavailable, match=rf"http_{code}"):
        LotOnlineClient(session=session).fetch_detail_fields(RAD, expected_external_id="lot-online:111")

    session = Session(response(code, url=RAD.replace("/111", "/222")))
    with pytest.raises(LotOnlineClientError) as error:
        LotOnlineClient(session=session).fetch_detail_fields(RAD, expected_external_id="lot-online:111")
    assert error.value.response.status_code == code


def test_rad_date_entrypoint_keeps_exact_partial_fields_after_governed_link_is_gone():
    catalogue = f"""<form name="product_form_111">
      <input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <dl><div><dt>Вид процедуры</dt><dd>Электронный аукцион</dd></div>
        <div><dt>Окончание приема заявок</dt><dd>24.12.2026 17:00 (МСК)</dd></div></dl>
      <a href="{PRIMARY_RAD}">Карточка РАД</a></form>""".encode()
    session = Session(response(200, url=RAD, content=catalogue), response(410, url=PRIMARY_RAD))
    connector = LotOnlineConnector()
    connector.client = LotOnlineClient(session=session)
    row = SimpleNamespace(
        source_system="lot-online.ru", external_id="lot-online:111", source_url=RAD, lot_url=RAD,
        title="Продажа имущества", description="", category="land", region_code="76", region_name="Ярославская область",
        address=None, cadastral_number=None, source_status="active", raw_data={},
    )
    detail = asyncio.run(fetch_dates(connector, row))
    assert detail.application_deadline == datetime(2026, 12, 24, 17)
    assert detail.application_start_at is detail.auction_at is None
    assert detail.raw_data["linked_date_outcome"] == "publication_unavailable"
    assert "primary_auction_url" not in detail.raw_data
    assert len(session.calls) == 2 and session.calls[1][1]["allow_redirects"] is False

    refusing = Session(response(200, url=RAD, content=catalogue), response(403, url=PRIMARY_RAD))
    connector.client = LotOnlineClient(session=refusing)
    with pytest.raises(requests.HTTPError) as caught:
        asyncio.run(fetch_dates(connector, row))
    assert caught.value.response.status_code == 403
