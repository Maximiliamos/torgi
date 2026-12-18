import pytest

from bankrotai.bidexpert import BidExpertClient
from bankrotai.connectors.etp_sources.arbbitlot import parse_detail
from bankrotai.torgi_russia import TorgiRussiaClient


@pytest.mark.parametrize("tail", [
    "Зарегистрировано: 2 человека. Собственник: иной текст.",
    ", проживает 1 гражданин, в залоге у банка.",
    ". Предмет залога, сведения о зарегистрированных лицах.",
    "Обременение: ипотека, сведения о третьих лицах.",
])
def test_torgi_russia_preserves_house_not_legal_notice(tail):
    expected = "Ярославская область, п. Сосновый, ул. Садовая, д. 10 к. 2"
    result = TorgiRussiaClient.parse_detail_payload({
        "information": (
            "<p>Дом и участок, кадастровые номера 76:08:010511:131 "
            f"и 76:08:010511:562, по адресу: {expected} {tail}</p>"
        ),
    })
    assert result["address"] == expected
    assert result["cadastral_numbers"] == ["76:08:010511:131", "76:08:010511:562"]


@pytest.mark.parametrize("name, expected, cadastres", [
    (
        "Квартира, адрес: Ярославская область, г. Рыбинск, ул. Садовая, д.18, к.2, "
        "кв.135, (предмет залога), кадастровый номер 76:04:010101:119",
        "Ярославская область, г. Рыбинск, ул. Садовая, д.18, к.2",
        ["76:04:010101:119"],
    ),
    ("Земельный участок, адрес:", None, []),
    (
        "Дом и участок, кадастровые номера 76:04:010101:119 и 76:04:010101:120.",
        None, ["76:04:010101:119", "76:04:010101:120"],
    ),
])
def test_arbbit_address_and_cadastre_cannot_cross_lot_table_cells(name, expected, cadastres):
    # ARBbitLot uses two field pairs per row. The report was triggered by
    # the schedule label/value adjacent to an actual address in "Наименование".
    lot = parse_detail(f"""
      <fieldset><legend>Информация о публичном предложении №0037071</legend>
        <table><tr><td>Границы смежного участка</td><td>77:01:010101:888</td></tr></table>
      </fieldset>
      <fieldset><legend>Информация о лоте №1</legend><table>
        <tr><td class="tdTitle">Наименование:</td><td class="tdContent">{name}</td>
            <td class="tdTitle">Дата окончания последнего интервала:</td>
            <td class="tdContent">03.10.2024 00:00</td></tr>
        <tr><td class="tdTitle">Начальная цена, руб.:</td><td class="tdContent">540 000,00</td></tr>
      </table></fieldset>""", detail_url="https://torgi.arbbitlot.ru/public/public-offers/lots/view/50001/")
    assert lot.address == expected
    assert lot.cadastral_number == (cadastres[0] if len(cadastres) == 1 else None)
    assert lot.raw_data["cadastral_numbers"] == cadastres


def test_bidexpert_reads_only_verified_lot_gallery_with_safe_provider_urls():
    # Provider's genuine layout uses fancybox links rather than img tags.
    gis = "https://torgi.gov.ru/new/file-store/v1/0123456789abcdef01234567?disposition=inline"
    parser = BidExpertClient()
    html = f"""<title>Дом, лот №123</title>
    <div class="bid-info">
      <div class="bid-card"><div class="bid-card-content-item">
        <span class="title">Описание лота:</span><span class="content">Дом</span>
      </div></div>
      <div class="bid-gallery"><div class="swiper">
        <a href="{gis}" data-fancybox="gallery"></a>
        <a href="/media/full.webp#duplicate" data-fancybox="gallery"></a>
        <a href="/media/full.webp" data-fancybox="gallery"></a>
        <a href="javascript:alert(1)" data-fancybox="gallery"></a>
        <a href="https://bidexpert.ru@outside.invalid/local.jpg" data-fancybox="gallery"></a>
        <a href="{gis}&amp;redirect=1" data-fancybox="gallery"></a>
        <a href="/docs/not-photo.pdf" data-fancybox="gallery"></a>
      </div></div>
    </div>
    <div class="related-card"><div class="bid-gallery">
      <a href="/media/wrong.jpg" data-fancybox="gallery"></a>
    </div></div>"""
    lot = parser.parse_detail_html(html, lot_id="123", endpoint="fixture")
    assert lot.raw_data["image_urls"] == [gis, "https://bidexpert.ru/media/full.webp"]
    with pytest.raises(ValueError, match="identity mismatch"):
        parser.parse_detail_html(html, lot_id="456", endpoint="fixture")


def test_exact_bidexpert_gallery_survives_list_only_update_without_cross_card_reuse():
    from types import SimpleNamespace

    from bankrotai.services.map_view import extract_map_image_urls
    from bankrotai.services.source_auction_facts import trusted_preview_raw
    from bankrotai.services.source_verification_metadata import preserve_verification_metadata

    url = "https://bidexpert.ru/media/point.jpg"
    previous_detail = {"image_urls": [url], "bidexpert_gallery_v1": {
        "source_system": "bidexpert.ru", "external_id": "bidexpert:123", "image_urls": [url],
    }}
    renewed = preserve_verification_metadata({"source_category": "realty"}, previous_detail)
    assert "image_urls" not in renewed
    for external_id, photos in (("bidexpert:123", [url]), ("bidexpert:456", [])):
        source = SimpleNamespace(source_system="bidexpert.ru", external_id=external_id, raw_data=renewed)
        assert extract_map_image_urls(trusted_preview_raw(source)) == photos


def test_mixed_bidexpert_provider_category_does_not_override_actual_transaction():
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

    for title, eligible in (("Аренда земельного участка", False), ("Продажа земельного участка", True)):
        html = f"""<title>Лот №123</title><div class="section-title">{title}</div>
        <div class="bid-card">
          <div class="bid-card-content-item">
            <span class="title">Описание лота:</span><span class="value">Земельный участок</span>
          </div>
          <div class="bid-card-content-item">
            <span class="title">Вид торгов:</span><span class="value">Аренда и продажа земельных участков</span>
          </div>
        </div>"""
        lot = BidExpertClient().parse_detail_html(html, lot_id="123", endpoint="fixture")
        assert lot.raw_data["provider_trade_category"] == "Аренда и продажа земельных участков"
        assert is_sale_real_estate_lot(lot) is eligible


def test_bidexpert_composite_detail_does_not_carry_second_asset_text_in_address():
    html = """<title>Здание с участком, лот №12</title>
    <div class="bid-info"><div class="bid-card"><div class="bid-card-content-item">
    <span class="title">Описание лота:</span><span class="content">
    Нежилое здание, кадастровый номер 76:09:160101:1207, по адресу: Ярославская область,
    Некрасовский район, рп.Некрасовское, ул.Комсомольская, д.12;-земельный участок
    площадью 686 кв.м., с кадастровым номером 76:09:160101:53
    </span></div></div></div>"""
    lot = BidExpertClient().parse_detail_html(html, lot_id="12", endpoint="fixture")
    assert lot.address.endswith("ул.Комсомольская, д.12")
    assert lot.raw_data["cadastral_numbers"] == ["76:09:160101:1207", "76:09:160101:53"]
    assert lot.cadastral_number is None
