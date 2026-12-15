from io import BytesIO
from zipfile import ZipFile
from unittest.mock import patch

from bankrotai.services.lot_location_documents import (
    asset_address, document_inputs, lot_section, read_attachment, attachment_bytes,
)
from bankrotai.services.lot_location_recovery import card_inputs, useful


def word(text):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml",
            '<w:document xmlns:w="urn:test"><w:p><w:r><w:t>' + text + '</w:t></w:r></w:p></w:document>')
    return stream.getvalue()


def test_location_does_not_include_viewing_contact_or_card_prose():
    from bankrotai.services.lot_location_recovery import clean_location

    address = "г. Казань, ул. Садовая, д. 10"
    assert clean_location(address + ", по предварительному согласованию времени визита по тел. 00000000000") == address
    assert clean_location(address + "; иные характеристики: квартира") == address
    assert clean_location("г. Казань, 00000000000") is None


def test_no_office_in_property_location():
    text = ("Предоставление земельного участка, вид разрешенного использования – ведение садоводства, "
            "расположенного: Российская Федерация, Костромская область, муниципальный округ Буйский, "
            "деревня Вакорино, земельный участок 9, площадью 6671,0 кв.м. Граждане могут подать "
            "заявление по адресу: г. Буй, ул. Октябрьской революции, д.1, кабинет 3.")
    address = asset_address(text)
    assert useful(address)
    assert address.endswith("Вакорино, земельный участок 9")
    assert asset_address("Адрес организатора: г. Буй, ул. Ленина, д. 5") is None


def test_read_docx_scoped_to_selected_lot():
    text = "Лот № 1: кадастровый номер 50:01:1234567:15\nЛот № 2: кадастровый номер 50:01:1234567:25"
    blob = word(text)
    assert read_attachment(blob) == (text, "docx")
    item = {"fileId": "a" * 24, "fileName": "Извещение.docx"}
    result = list(document_inputs({"lotNumber": 2, "noticeAttachments": [item]}, lambda _: blob))
    assert result[0][0] == {"50:01:1234567:25"}
    assert result[0][2]["scope"] == "noticeAttachments"
    assert lot_section("кадастровый номер 50:01:1234567:25", 2, True) == ""
    assert lot_section("Лот № 1: объект", 2, False) == ""


def test_no_ocr_cadastral_guess_or_external_download():
    with patch("requests.get") as get:
        assert attachment_bytes({"fileId": "https://example.org/", "fileSize": 12}) is None
        get.assert_not_called()
    with patch("bankrotai.services.lot_location_documents.read_attachment",
               return_value=("Кадастровый номер 50:01:1234567:99", "ocr")):
        result = list(document_inputs({"lotNumber": 1, "lotAttachments": [
            {"fileId": "a" * 24, "fileName": "scan.jpg"}]}, lambda _: b"img"))
        assert not result[0][0]


def test_characteristic_does_not_promote_conditional_id_or_adjacent_parcel():
    nums, _ = card_inputs({"characteristics": [
        {"name": "Кадастровый номер земельного участка", "characteristicValue": "62:02:0020506:770"},
        {"name": "Кадастровый номер земельного участка", "characteristicValue": "02:01:070402:ЗУ1"},
        {"name": "Кадастровый номер соседнего участка", "characteristicValue": "62:02:0020506:771"},
    ]})
    assert nums == {"62:02:0020506:770"}
