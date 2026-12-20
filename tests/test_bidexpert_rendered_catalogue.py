from types import SimpleNamespace

import pytest

from bankrotai.bidexpert import BidExpertClient
from bankrotai.scraper_contracts import BidExpertSearchFilters


def card(native_id, *, heading_id=None, price="382 500 ₽", deadline="26-01-2027, 09:00", outside=""):
    return f"""
      <article class="bids-card">
        <a class="bids-card-link" href="/bids/lot/?n={native_id}">
          <div class="bids-card-heading"><h2>Лот №{heading_id or native_id} Ленинградская область</h2>
            <span class="bids-card-status">Опубликован</span></div>
          <div class="bids-card-price">{price}</div>
          <div class="bids-card-deadline"><strong>Подача заявок до:</strong><span>{deadline}<br>(38 дней)</span></div>
          <div class="bids-card-description"><p>Недвижимость</p>
            <p>Здание (гараж), кадастровый № 47:01:1012001:1364, расположенный по адресу: Ленинградская область, г. Пример, ул. Примерная, д. 7</p></div>
        </a>
        {outside}
      </article>"""


def page(body, first, last=2):
    return f"""
        <div class="bids-full-list">{body}</div><span class="pages">Страница {first} из {last}</span>
        <div class="bids-card"><a class="bids-card-link" href="/bids/lot/?n=999">Соседняя реклама</a></div>
        """


def test_rendered_catalogue_recovers_exact_card_without_guessed_price_or_zone(monkeypatch):
    client = BidExpertClient()
    response = SimpleNamespace(text=page(card("1001"), 1), url="https://bidexpert.ru/bids/?p=1")
    calls = []
    monkeypatch.setattr(client, "_get_with_retry", lambda **kwargs: calls.append(kwargs) or response)
    lots, meta = client.search_lots(BidExpertSearchFilters(page=1))
    assert len(calls) == 1
    assert meta["raw_ids"] == ["bidexpert:1001"]
    assert len(meta["raw_page_signature"]) == 64
    assert meta["has_more"] and meta["catalogue_pagination"] == "more"
    lot = lots[0]
    assert lot.external_id == "bidexpert:1001"
    assert lot.cadastral_number == "47:01:1012001:1364"
    assert lot.address == "Ленинградская область, г. Пример, ул. Примерная, д. 7"
    assert lot.auction_status == "scheduled"
    assert lot.start_price is lot.current_price is lot.application_deadline is None
    assert lot.raw_data["catalogue_display_price"] == 382500
    assert "26-01-2027" in lot.raw_data["catalogue_deadline_text"]
    response.text = page(card("1002", price="Начальная цена: 500 000 ₽", deadline="26-01-2027, 09:00 (МСК)"), 2)
    lots, meta = client.search_lots(BidExpertSearchFilters(page=2))
    assert meta["catalogue_pagination"] == "terminal" and not meta["has_more"]
    assert lots[0].start_price == 500000 and lots[0].application_deadline.hour == 9


@pytest.mark.parametrize("inside", [card("1001", heading_id="1002"), card("1001") * 2,
    card("1001", outside='<a href="/bids/lot/?n=999">Другой лот</a>')])
def test_rendered_scope_refuses_conflicting_or_repeated_card(inside):
    with pytest.raises(RuntimeError, match="identity|repeats"):
        BidExpertClient().parse_listing_html(page(inside, 1), filters=BidExpertSearchFilters())


def test_rendered_page_repeat_still_rejects_false_terminal(monkeypatch):
    client = BidExpertClient()
    response = SimpleNamespace(text=page(card("1001"), 1), url="https://bidexpert.ru/bids/")
    monkeypatch.setattr(client, "_get_with_retry", lambda **kwargs: response)
    client.search_lots(BidExpertSearchFilters(page=1))
    response.text = page(card("1001"), 2)
    with pytest.raises(RuntimeError, match="repeated"):
        client.search_lots(BidExpertSearchFilters(page=2))


def test_rendered_mixed_region_assets_do_not_select_first_region_or_address():
    html = card("1001").replace("д. 7</p>", "д. 7; земельный участок, кадастровый № 76:23:060906:119</p>")
    lot, = BidExpertClient().parse_listing_html(page(html, 1), filters=BidExpertSearchFilters())
    assert lot.raw_data["cadastral_numbers"] == ["47:01:1012001:1364", "76:23:060906:119"]
    assert lot.region_slug is lot.address is lot.cadastral_number is None


@pytest.mark.parametrize(("price", "start", "current"), [
    ("Начальная цена: 900 000 ₽ Текущая цена: 650 000 ₽", 900000, 650000),
    ("Текущая цена: 65 000,50 руб. Начальная цена: 90 000 руб.", 90000, 65000.5),
    ("Начальная цена: по запросу, задаток 50 000 ₽", None, None),
    ("Начальная цена: 10 000 ₽ Начальная цена: 15 000 ₽", None, None),
    ("Начальная цена: 15 000 ₽</div><div class='bids-card-price'>Текущая цена: 12 000 ₽", 15000, 12000),
    ("Начальная цена: -5 000 ₽", None, None),
    ("Начальная цена: 1 200 000 ₽/мес.", None, None),
])
def test_rendered_prices_require_unambiguous_amount_per_role(monkeypatch, price, start, current):
    client = BidExpertClient()
    response = SimpleNamespace(text=page(card("1001", price=price), 1), url="https://bidexpert.ru/bids/?p=1")
    monkeypatch.setattr(client, "_get_with_retry", lambda **kwargs: response)
    lots, _ = client.search_lots(BidExpertSearchFilters(page=1))
    assert (lots[0].start_price, lots[0].current_price) == (start, current)


def test_lease_only_page_keeps_pagination_and_raw_ids(monkeypatch):
    client = BidExpertClient()
    html = page(card("1001").replace("Здание (гараж)", "Право аренды земельного участка"), 1)
    response = SimpleNamespace(text=html, url="https://bidexpert.ru/bids/?p=1")
    monkeypatch.setattr(client, "_get_with_retry", lambda **kwargs: response)
    lots, meta = client.search_lots(BidExpertSearchFilters(page=1))
    assert not lots and meta["has_more"] and meta["raw_ids"] == ["bidexpert:1001"]
