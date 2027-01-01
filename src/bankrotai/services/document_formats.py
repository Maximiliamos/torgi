"""Bounded offline format reader for immutable, already-authorized bytes."""
from __future__ import annotations

import io
import re
import stat
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

MAX_BYTES = 8 * 1024 * 1024
MAX_XML = 4 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MAX_TEXT = 500_000
MAX_PAGES = 12
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


class Rejected(ValueError):
    """Fixed reason code, never raw source bytes."""


@dataclass(frozen=True)
class Decoded:
    mode: str
    lines: tuple[tuple[str, str], ...]
    # A scanned/mixed object can never be evidence for a field.
    review: str | None = None


def _xml(z: zipfile.ZipFile, name: str) -> ET.Element:
    info = z.getinfo(name)
    if info.file_size > MAX_XML:
        raise Rejected("xml_limit")
    data = z.read(info).decode("utf-8-sig", "strict")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", data, re.I):
        raise Rejected("xml_entities")
    return ET.fromstring(data)


def _guard(z: zipfile.ZipFile) -> None:
    entries = z.infolist()
    names: set[str] = set()
    if len(entries) > 512 or sum(i.file_size for i in entries) > MAX_TOTAL:
        raise Rejected("archive_limit")
    for i in entries:
        name = i.filename
        path = PurePosixPath(name)
        if (not name or path.is_absolute() or ".." in name.split("/") or "\\" in name
                or ":" in name or name.casefold() in names or i.flag_bits & 1
                or stat.S_ISLNK(i.external_attr >> 16)):
            raise Rejected("unsafe_archive_path")
        names.add(name.casefold())
        if (i.file_size > MAX_XML or i.file_size > max(1024, i.compress_size * 200)):
            raise Rejected("archive_ratio")
        lower = name.casefold()
        if any(x in lower for x in ("vbaproject", "activex", "externallinks", "/embeddings/", "macrosheets", "querytables", "connections.xml")):
            raise Rejected("active_content")
        if lower.endswith(".rels"):
            for rel in _xml(z, name):
                target = rel.attrib.get("Target", "")
                if (rel.attrib.get("TargetMode", "").casefold() == "external"
                        or re.match(r"^[a-z]+:", target, re.I) or "\\" in target
                        or ".." in target.split("/")):
                    raise Rejected("external_or_unsafe_relationship")
    content_types = _xml(z, "[Content_Types].xml")
    for element in content_types:
        typ = element.attrib.get("ContentType", "").casefold()
        if "macroenabled" in typ or "vba" in typ:
            raise Rejected("active_content")


def _bound(mode: str, lines: list[tuple[str, str]]) -> Decoded:
    if sum(len(line) + 1 for _, line in lines) > MAX_TEXT or len(lines) > 20_000:
        raise Rejected("text_limit")
    return Decoded(mode, tuple(lines))


def _office(blob: bytes, mime: str) -> Decoded:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        _guard(z)
        types = _xml(z, "[Content_Types].xml")
        declared = {el.attrib.get("PartName"): el.attrib.get("ContentType") for el in types}
        if mime == DOCX:
            if declared.get("/word/document.xml") != "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml" or "xl/workbook.xml" in z.namelist():
                raise Rejected("mime_mismatch")
            # Complex revisions/alternative parts cannot be safely interpreted as one current body.
            if any(re.match(r"word/(?:header|footer|footnotes|endnotes|comments)", p, re.I) for p in z.namelist()):
                raise Rejected("complex_document_scope")
            doc = _xml(z, "word/document.xml")
            if any(doc.find(".//" + W + tag) is not None for tag in ("ins", "del", "altChunk", "object", "fldSimple", "instrText", "fldChar")):
                raise Rejected("complex_document_scope")
            lines = []
            for idx, paragraph in enumerate(doc.iter(W + "p"), 1):
                value = "".join(t.text or "" for t in paragraph.iter(W + "t"))
                if "\n" in value or "\r" in value:
                    raise Rejected("ambiguous_paragraph")
                lines.append((f"body/paragraph/{idx}", value))
            return _bound("docx", lines)

        if declared.get("/xl/workbook.xml") != "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml" or "word/document.xml" in z.namelist():
            raise Rejected("mime_mismatch")
        workbook = _xml(z, "xl/workbook.xml")
        sheets = list(workbook.iter(S + "sheet"))
        if len(sheets) != 1 or sheets[0].attrib.get("state", "visible") != "visible":
            raise Rejected("ambiguous_sheet")
        relationships = _xml(z, "xl/_rels/workbook.xml.rels")
        targets = [rel.attrib.get("Target", "") for rel in relationships
                   if rel.attrib.get("Id") == sheets[0].attrib.get(R + "id")
                   and rel.attrib.get("Type", "").endswith("/worksheet")]
        if len(targets) != 1:
            raise Rejected("sheet_identity")
        path = targets[0].lstrip("/") if targets[0].startswith("/") else "xl/" + targets[0]
        if not re.fullmatch(r"xl/worksheets/sheet[0-9]+\.xml", path):
            raise Rejected("sheet_identity")
        sheet = _xml(z, path)
        if sheet.find(".//" + S + "f") is not None:
            raise Rejected("formula_present")
        if any(c.attrib.get("hidden") in {"1", "true"} for c in sheet.iter(S + "col")):
            raise Rejected("ambiguous_sheet")
        if sheet.find(".//" + S + "mergeCell") is not None:
            raise Rejected("ambiguous_sheet")
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = ["".join(t.text or "" for t in si.iter(S + "t"))
                       for si in _xml(z, "xl/sharedStrings.xml").iter(S + "si")]
        lines = []
        seen_rows: set[int] = set()
        for row in sheet.iter(S + "row"):
            row_id = int(row.attrib.get("r", "0"))
            if not 1 <= row_id <= 20_000 or row_id in seen_rows or row.attrib.get("hidden") in {"1", "true"}:
                raise Rejected("ambiguous_sheet")
            seen_rows.add(row_id)
            cells: dict[str, str] = {}
            for cell in row.findall(S + "c"):
                address = cell.attrib.get("r", "")
                if address not in {f"A{row_id}", f"B{row_id}"} or address in cells:
                    raise Rejected("ambiguous_sheet")
                kind = cell.attrib.get("t", "n")
                if kind == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iter(S + "t"))
                elif kind == "s":
                    index = int(cell.findtext(S + "v", "-1"))
                    if not 0 <= index < len(strings):
                        raise Rejected("invalid_cell")
                    value = strings[index]
                elif kind == "n":
                    value = cell.findtext(S + "v", "")
                else:
                    raise Rejected("invalid_cell")
                if "\n" in value or "\r" in value:
                    raise Rejected("ambiguous_cell")
                cells[address] = value
            left, right = cells.get(f"A{row_id}", ""), cells.get(f"B{row_id}", "")
            if right and not left:
                raise Rejected("ambiguous_cell")
            if left:
                locator = f"sheet/1/A{row_id}:B{row_id}" if right else f"sheet/1/A{row_id}"
                lines.append((locator, f"{left.rstrip(':')}: {right}" if right else left))
        return _bound("xlsx", lines)


def _run(args: list[str], directory: Path, *, timeout: int = 10) -> str:
    # Fixed arguments, bounded process and disk output. No shell or network client.
    output = directory / "stdout"
    with output.open("wb") as stream:
        subprocess.run(["prlimit", "--as=805306368", "--cpu=8", "--fsize=2097152", "--", *args],
                       cwd=directory, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.DEVNULL,
                       timeout=timeout, check=True,
                       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"})
    if output.stat().st_size > MAX_TEXT:
        raise Rejected("text_limit")
    return output.read_text(encoding="utf-8", errors="strict")


def _pdf(blob: bytes) -> Decoded:
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        (directory / "input.pdf").write_bytes(blob)
        info = _run(["pdfinfo", "input.pdf"], directory)
        pages = re.search(r"(?m)^Pages:\s+(\d+)\s*$", info)
        if not pages or not 1 <= int(pages[1]) <= MAX_PAGES or not re.search(r"(?m)^Encrypted:\s+no\s*$", info):
            raise Rejected("pdf_page_or_encryption")
        n = int(pages[1])
        body = _run(["pdftotext", "-f", "1", "-l", str(n), "-layout", "input.pdf", "-"], directory)
        parts = body.split("\f")
        if parts[-1] == "":
            parts.pop()
        if len(parts) != n:
            raise Rejected("pdf_page_identity")
        scanned = [i for i, p in enumerate(parts, 1) if len(re.findall(r"[А-Яа-яЁёA-Za-z]", p)) < 20]
        if scanned:
            # At most one scanned page, local OCR, still review-only.
            page = str(scanned[0])
            try:
                _run(["pdftoppm", "-f", page, "-l", page, "-singlefile", "-scale-to", "1800", "-png", "input.pdf", "page"], directory)
                ocr = _run(["tesseract", "page.png", "stdout", "-l", "rus"], directory)
                result = _bound("ocr", [(f"page/{page}/ocr/line/{i}", line)
                                         for i, line in enumerate(ocr.splitlines(), 1)])
                return Decoded(result.mode, result.lines, "ocr_requires_review")
            except (OSError, subprocess.SubprocessError, ValueError):
                return Decoded("ocr", (), "ocr_failed_or_unavailable")
        return _bound("pdf", [(f"page/{page}/line/{i}", line)
                              for page, part in enumerate(parts, 1)
                              for i, line in enumerate(part.splitlines(), 1)])


def decode_document(blob: bytes, mime: str | None) -> Decoded:
    if not 0 < len(blob) <= MAX_BYTES:
        raise Rejected("file_size")
    try:
        if mime == "text/plain":
            if blob.startswith((b"PK", b"%PDF", b"\xd0\xcf\x11\xe0")) or b"\x00" in blob:
                raise Rejected("mime_mismatch")
            return _bound("text", [(f"line/{i}", line) for i, line in enumerate(blob.decode("utf-8-sig").splitlines(), 1)])
        if mime in {DOCX, XLSX} and blob.startswith(b"PK\x03\x04"):
            return _office(blob, mime)
        if mime == "application/pdf" and blob.startswith(b"%PDF-"):
            return _pdf(blob)
        raise Rejected("unsupported_or_mime_mismatch")
    except Rejected:
        raise
    except (ValueError, OSError, KeyError, RuntimeError, zipfile.BadZipFile, ET.ParseError, subprocess.SubprocessError):
        raise Rejected("decoder_failure") from None
