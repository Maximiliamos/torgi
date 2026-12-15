"""Read bounded public GIS attachments for the selected lot, never arbitrary URLs."""
from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import requests

MAX_BYTES = 8 * 1024 * 1024
CAD = re.compile(r"(?<![\d:])\d{2}:\d{2}:\d{6,7}:\d{1,10}(?![\w:])")
LOT = re.compile(r"(?im)(?:^|[;.\n])\s*лот(?:а)?\s*(?:№|номер|N)?\s*(\d{1,6})\b")
BAD = re.compile(r"организатор|место приема|контакт|заявител|осмотр|почтовый адрес|регистраци[ия] участник|смежн|гранича|ориентир|правообладател|место проведения", re.I)


def attachment_bytes(item):
    file_id = str(item.get("fileId") or "")
    size = int(item.get("fileSize") or 0)
    if not re.fullmatch(r"[a-fA-F0-9]{24}", file_id) or not 0 < size <= MAX_BYTES:
        return None
    with requests.get("https://torgi.gov.ru/new/file-store/v1/" + file_id,
                      params={"disposition": "inline"}, stream=True,
                      timeout=(3, 10), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            return None
        buf = bytearray()
        for block in response.iter_content(65536):
            if len(buf) + len(block) > size:
                return None
            buf.extend(block)
        return bytes(buf) if len(buf) == size else None


def _tool(args, directory):
    # Fixed executable/arguments. Limit parser CPU, memory, output and lifetime.
    result = subprocess.run(
        ["prlimit", "--as=805306368", "--cpu=12", "--fsize=12582912", "--", *args],
        cwd=directory, stdin=subprocess.DEVNULL, capture_output=True, timeout=16,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"},
        check=True,
    )
    return result.stdout[:500_000].decode("utf-8", "replace")


def read_attachment(blob):
    if not blob or len(blob) > MAX_BYTES:
        return "", ""
    if blob.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            part = archive.getinfo("word/document.xml")
            if part.file_size > 4_000_000:
                return "", ""
            xml = archive.read(part)
            if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                return "", ""
            doc = ElementTree.fromstring(xml)
            return "\n".join("".join(n.text or "" for n in p.iterfind(".//{*}t"))
                             for p in doc.iterfind(".//{*}p"))[:500_000], "docx"
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "input"
        path.write_bytes(blob)
        image = "input"
        if blob.startswith(b"%PDF"):
            text = _tool(["pdftotext", "-f", "1", "-l", "12", "-layout", "input", "-"], directory)
            if len(re.findall("[А-Яа-я]", text)) > 60:
                return text, "pdf"
            _tool(["pdftoppm", "-singlefile", "-scale-to", "2200", "-png", "input", "page"], directory)
            image = "page.png"
        elif blob.startswith(b"\xd0\xcf\x11\xe0"):
            return _tool(["antiword", "-m", "UTF-8.txt", "input"], directory), "doc"
        elif not blob.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
            return "", ""
        return _tool(["tesseract", image, "stdout", "-l", "rus"], directory), "ocr"


def lot_section(text, number, shared):
    matches = list(LOT.finditer(text))
    if not matches:
        return "" if shared or re.search(r"\bлот(?:а|ы|ов)?\s*№\s*\d", text, re.I) else text
    hits = [i for i, m in enumerate(matches) if m[1] == str(number)]
    if len(hits) != 1:
        return ""
    index = hits[0]
    return text[matches[index].end():matches[index + 1].start() if index + 1 < len(matches) else len(text)]



def asset_address(text):
    """Match only the property clause, stopping before size, contacts and application instructions."""
    text = " ".join(text.replace("|", " ").split())
    matches = set()
    for match in re.finditer(
        r"(?:расположенн\w*|расположен[аоы]?|находящ\w*)\s*(?:по\s+(?:строительному\s+)?адресу|в\s+границах)?\s*[:–-]\s*"
        r"|(?:адрес|местоположение)\s+(?:объекта(?: недвижимости)?|имущества|земельного участка|квартиры|здания)\s*[:–-]\s*",
        text, re.I,
    ):
        before = text[max(0, match.start()-210):match.start()]
        if BAD.search(before[-65:]) or not re.search(
            r"участ|земл|здани|помещени|объект|недвижим|квартир|имуществ|жилой дом|машино-мест",
            before + match[0], re.I
        ):
            continue
        value = re.split(
            r"(?:,\s*|\s+)(?:площад|общей площад|с условным|с кадастров|кадастров|категория|вид разреш|система координат|проектн|поз\.|в целях|срок|для |граждане|заявлени|организатор|способ подач)"
            r"|;|\.\s+(?=[А-ЯЁ][а-яё]{3,}\s+(?:вправе|могут|принимаются))",
            text[match.end():match.end()+420], maxsplit=1, flags=re.I,
        )[0].strip(" ,.")
        if 8 <= len(value) <= 300 and not BAD.search(value) and not re.search(
                r"кабинет|офис|заявлен|при[её]м|торгов|телефон|администраци|аукцион|осмотр", value, re.I):
            matches.add(value)
    return next(iter(matches)) if len(matches) == 1 else None


def document_inputs(payload, fetch=attachment_bytes):

    seen: set[str] = set()
    for field in ("lotAttachments", "noticeAttachments"):
        items = payload.get(field) or []
        for item in items[:10]:
            if not isinstance(item, dict):
                continue
            key = item.get("fileId")
            if not key or key in seen or len(seen) >= 3:
                continue
            if not re.search(r"\.(?:docx?|pdf|jpe?g|png)$", str(item.get("fileName")), re.I):
                continue
            seen.add(key)
            try:
                blob = fetch(item)
                if not blob:
                    continue
                text, mode = read_attachment(blob)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 429:
                    raise
                continue
            except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError,
                    subprocess.SubprocessError, RuntimeError):
                continue
            section = lot_section(text, payload.get("lotNumber"), field == "noticeAttachments")
            if not section:
                continue
            lines = [line for line in section.splitlines() if not BAD.search(line)]
            safe = "\n".join(lines)
            numbers = {m[1] for m in re.finditer(
                r"кадастров(?:ый|ым|ого)\s+номер(?:ом|а)?\s*(?:земельного участка|объекта)?\s*[:№-]?\s*("
                + CAD.pattern + ")", safe, re.I)}
            # Scan numbers can be wrong by one digit. Require independent confirmation.
            if mode == "ocr" or len(set(CAD.findall(section))) > 1 or re.search(
                    r"смежн|гранича|соседн|исходн\w* участ|образуем\w* из", section, re.I):
                numbers.clear()
            address = asset_address(section)
            yield numbers, address, {"file_id": key, "sha256": hashlib.sha256(blob).hexdigest(),
                                     "format": mode, "scope": field}
