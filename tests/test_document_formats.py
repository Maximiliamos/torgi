from io import BytesIO
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from bankrotai.services.document_formats import DOCX, XLSX, Rejected, decode_document
from bankrotai.services.document_evidence import interpret_fields

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"


def pack(entries):
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as zip_file:
        for name, value in entries.items():
            zip_file.writestr(name, value)
    return data.getvalue()


def word_extra(extra=None, paragraph=None):
    entries = {
        "[Content_Types].xml": '<Types><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "word/document.xml": f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Лот № 7</w:t></w:r></w:p>'
                             f'<w:p><w:r><w:t>{paragraph or "Кадастровый номер объекта: 76:01:1234567:10"}</w:t></w:r></w:p></w:body></w:document>',
    }
    entries.update(extra or {})
    return pack(entries)


def sheet_blob(cell_extra="", extra=None):
    entries = {
        "[Content_Types].xml": '<Types><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
        "xl/workbook.xml": f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets><sheet name="Auction" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{P}"><Relationship Id="rId1" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Лот № 7</t></is></c></row>'
                                  '<row r="2"><c r="A2" t="inlineStr"><is><t>Кадастровый номер объекта</t></is></c>'
                                  f'<c r="B2" t="inlineStr"><is><t>76:01:1234567:10</t></is>{cell_extra}</c></row></sheetData></worksheet>',
    }
    entries.update(extra or {})
    return pack(entries)


@pytest.mark.parametrize("content,mime,location", [
    (word_extra(), DOCX, "body/paragraph/2"),
    (sheet_blob(), XLSX, "sheet/1/A2:B2"),
    ("Лот № 7\nКадастровый номер объекта: 76:01:1234567:10".encode(), "text/plain", "line/2"),
])
def test_labelled_property_and_location(content, mime, location):
    result = decode_document(content, mime)
    assert result.lines[1][0] == location
    fields = interpret_fields("\n".join(line for _, line in result.lines), lot_number="7")
    assert fields["cadastral_number"]["value"] == "76:01:1234567:10"


@pytest.mark.parametrize("blob,mime", [
    (word_extra(), XLSX),
    (word_extra(), "text/plain"),
    (sheet_blob("<f>1+1</f>"), XLSX),
    (word_extra({"../escape.xml": "x"}), DOCX),
    (word_extra({"word/vbaProject.bin": b"x"}), DOCX),
    (word_extra({"word/document.xml": "<!DOCTYPE x [<!ENTITY x 'x'>]><x/>"}), DOCX),
    (word_extra({"word/_rels/document.xml.rels": '<Relationships><Relationship TargetMode="External" Target="https://invalid.example"/></Relationships>'}), DOCX),
    (word_extra({"padding": b"A" * 1_000_000}), DOCX),
])
def test_untrusted_format_rejected(blob, mime):
    with pytest.raises(Rejected):
        decode_document(blob, mime)


def test_pdf_text_page_provenance():
    info = "Pages: 2\nEncrypted: no\n"
    content = "Лот № 7\nКадастровый номер объекта: 76:01:1234567:10\fАдрес объекта недвижимости: г. Тестовый, ул. Лесная, д. 3\f"
    with patch("bankrotai.services.document_formats._run", side_effect=[info, content]):
        result = decode_document(b"%PDF-1.4\n", "application/pdf")
    assert [position for position, _ in result.lines] == ["page/1/line/1", "page/1/line/2", "page/2/line/1"]


def test_pdf_over_limit_and_encrypted_rejected():
    for info in ["Pages: 13\nEncrypted: no\n", "Pages: 2\nEncrypted: yes\n"]:
        with patch("bankrotai.services.document_formats._run", return_value=info):
            with pytest.raises(Rejected):
                decode_document(b"%PDF-1.4\n", "application/pdf")


def test_pdf_ocr_remains_review_and_local_failure_closed():
    info = "Pages: 1\nEncrypted: no\n"
    with patch("bankrotai.services.document_formats._run", side_effect=[info, "\f", "", "Лот № 7"]):
        result = decode_document(b"%PDF-1.4\n", "application/pdf")
    assert result.review == "ocr_requires_review"
    with patch("bankrotai.services.document_formats._run", side_effect=[info, "\f", OSError()]):
        assert decode_document(b"%PDF-1.4\n", "application/pdf").review == "ocr_failed_or_unavailable"


def test_multiple_cad_numbers_stay_review():
    result = interpret_fields("Лот № 7\nКадастровый номер объекта: 76:01:1234567:10\nСмежный: 76:01:1234567:11", lot_number="7")
    assert result["cadastral_number"]["state"] == "review"

def synthetic_pdf():
    stream = b"BT /F1 12 Tf 40 740 Td (Synthetic auction object notice, text page) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def test_synthetic_real_pdf_when_local_tools_are_installed():
    import shutil
    import sys
    if sys.platform != "linux" or not all(shutil.which(name) for name in ("prlimit", "pdfinfo", "pdftotext")):
        pytest.skip("bounded local Linux PDF tools unavailable")
    result = decode_document(synthetic_pdf(), "application/pdf")
    assert result.mode == "pdf" and result.review is None
    assert any("Synthetic auction object notice" in line and loc.startswith("page/1/")
               for loc, line in result.lines)
