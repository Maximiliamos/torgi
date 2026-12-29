from email.message import EmailMessage

import pytest

from bankrotai.connectors.etp_sources.chrome_cards import replay

URL = "https://utp.sberbank-ast.ru/Catalog/NBT/GoodsView/11/0/0/57402"


def archive(path, url):
    message = EmailMessage()
    message["Snapshot-Content-Location"] = URL
    message.add_related("""
    <div class="catalog-page__layout">
      <a class="catalog-page__procedure-link">SBR013-2611060002-0</a>
      <span class="catalog-page__bid-label">Лот 1</span>
      Продажа имущества (предприятия) банкротов • Публичное предложение
      <h1 class="bidName">Жилое помещение, кадастровый номер 47:20:0000000:13374</h1>
      Начало приёма заявок 09.11.2026 10:00 Окончание приёма заявок 28.12.2026 10:00
      Подведение итогов 28.12.2026 17:00
      <div class="bid-card__status">Состоялся(-ась)</div>
      Начальная цена <div class="bid-card__price">5 475 600 ₽</div>
    </div>
    Адрес: чужой адрес управляющего Текущая цена 36 000 ₽
    """, subtype="html")
    message.get_payload()[0]["Content-Location"] = url
    path.write_bytes(message.as_bytes())
    return path


def test_chrome_lot_excludes_other_cards(tmp_path):
    path = archive(tmp_path / "lot.mhtml", URL)
    row, = replay([path])
    assert row["address"] is None and row["auction_at"] is None
    assert row["start_price"] == 5475600 and row["auction_status"] == "closed"
    assert row["cadastral_number"] == "47:20:0000000:13374"
    with pytest.raises(ValueError, match="Duplicate"):
        replay([path, path])


def test_reject_frame(tmp_path):
    with pytest.raises(ValueError, match="mismatch"):
        replay([archive(tmp_path / "lot.mhtml", URL + "1")])

def test_live_targets_only_public_exact_lots():
    from bankrotai.connectors.etp_sources.chrome_live import targets

    assert targets(URL)[0][0] == URL
    parent = "https://bankrotstvo.electro-torgi.ru/oaof/43244"
    lot = parent + "/lots/39142"
    assert [url for url, _ in targets(lot)] == [parent, lot]
    for wrong in (parent, lot + "?query", "https://example.net/lots/39142", URL + "#other"):
        with pytest.raises(ValueError):
            targets(wrong)


def test_refusal_stops_before_reading_dom():
    from unittest.mock import Mock

    from bankrotai.connectors.etp_sources.chrome_live import read_page

    page = Mock(url=URL)
    page.goto.return_value.status = 429
    with pytest.raises(RuntimeError, match="429"):
        read_page(page, URL, "h1")
    page.locator.assert_not_called()
    page.goto.assert_called_once()


@pytest.mark.parametrize("body,delay,expected", [
    ("<title>Торги</title><p>Проверка браузера…</p>", None, True),
    ("Проверка браузера...", "90", False),
    ("Проверка браузера...<input name=captcha>", None, False),
    ("Доступ ограничен", None, False),
    ("Too many requests", None, False),
])
def test_passive_notice_only(body, delay, expected):
    from unittest.mock import Mock

    from bankrotai.connectors.etp_sources.chrome_live import browser_notice

    response = Mock()
    response.header_value.return_value = delay
    response.body.return_value = body.encode()
    assert browser_notice(response) is expected


def test_site_finishes_its_own_check():
    from unittest.mock import Mock

    from bankrotai.connectors.etp_sources.chrome_live import navigate

    url = "https://bankrotstvo.electro-torgi.ru/oaof/43244"
    page = Mock(url=url)
    notice = Mock(status=429, frame=page.main_frame, url=url)
    notice.header_value.return_value = None
    notice.body.return_value = "Проверка браузера...".encode()
    ready = Mock(status=200, frame=page.main_frame, url=url)

    def visit(*args, **kwargs):
        page.on.call_args.args[1](notice)
        return notice

    page.goto.side_effect = visit
    page.wait_for_timeout.side_effect = lambda _: page.on.call_args.args[1](ready)
    navigate(page, url)
    page.goto.assert_called_once()
    page.reload.assert_not_called()
    page.wait_for_load_state.assert_called_once()


def test_separate_price_labels(tmp_path):
    from bankrotai.connectors.etp_sources.chrome_cards import parse_pages, read_snapshot

    _, html = read_snapshot(archive(tmp_path / "card.mhtml", URL))
    html = html.replace('Начальная цена <div class="bid-card__price">5 475 600 ₽</div>', """
        <section class="bid-card__price-section">
            <div class="bid-card__caption">Начальная цена</div>
            <div class="bid-card__price">768 240 ₽</div>
            <div class="bid-card__caption">Текущая цена</div>
            <div class="bid-card__price">660 686 ₽</div>
        </section>""")
    row, = parse_pages({URL: html})
    assert (row["start_price"], row["current_price"]) == (768240, 660686)
    with pytest.raises(ValueError, match="price labels"):
        parse_pages({URL: html.replace("Текущая цена", "Начальная цена")})
