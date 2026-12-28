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