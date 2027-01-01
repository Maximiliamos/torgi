"""Read the specific lot's attachment. A calendar day never means midnight."""
from datetime import date, datetime
import hashlib
import re
import subprocess
from xml.etree import ElementTree
import zipfile

import requests

from bankrotai.services.lot_location_documents import MAX_BYTES, read_attachment

LINK = re.compile(r"https://com\.roseltorg\.ru/file/get/t/LotDocuments/id/[0-9]+/name/[\w%.\[\]()+,-]+\.(?:docx?|pdf)", re.I)
LOT_PDF = re.compile(
    r"https://178fz\.roseltorg\.ru/file/get/t/LotDocuments/id/[0-9]+/name/"
    r"[\w. ()-]+\.Лотовая[ _]документация\.[0-9]+(?:_-_)?\.pdf", re.I,
)
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DAY = r"(?:[«\"]?(\d{1,2})[»\"]?\s+([а-я]+)\s+(\d{4})(?:\s+года|\s+г\.)?|(\d{2}\.\d{2}\.\d{4}))"
CLOCK = r"(?:(?:в|до|с) )?(\d{1,2})(?::| час\.? )(\d{2})(?: мин\.?)? (?:по московскому времени|\(мск\)|мск)"


def document_start(text, deadline):
    text = " ".join(text.lower().replace("ё", "е").split())
    if not deadline or len(set(re.findall(r"лот(?:а)?\s*№\s*(\d+)", text))) > 1:
        return None
    stamps = []
    for boundary in ("начала", "окончания"):
        label = rf"(?:срок|дата(?: и время)?) {boundary} (?:приема|подачи) заявок"
        if len(re.findall(label, text)) != 1:
            return None
        match = re.search(label + r"\s*[:–—-]\s*" + DAY + r"(?: " + CLOCK + r")?(?=[;•]|$)", text)
        if not match:
            return None
        d, month, year, numeric, h, m = match.groups()
        try:
            day = datetime.strptime(numeric, "%d.%m.%Y").date() if numeric else date(
                int(year), MONTHS.index(month) + 1, int(d))
            stamp = datetime(day.year, day.month, day.day, int(h), int(m)) if h else None
        except ValueError:
            return None
        stamps.append((day, stamp))
    start, clock = stamps[0]
    if stamps[1][1] != deadline or start > deadline.date() or (clock and clock >= deadline):
        return None
    return clock or start


def schedule_link(url):
    return isinstance(url, str) and bool(LINK.fullmatch(url) or LOT_PDF.fullmatch(url))


def enrich(lot, session, timeout):
    url = lot.raw_data.get("schedule_attachment")
    if lot.application_start_at:
        lot.raw_data["start_check"] = "card_clock"
        return lot
    if not schedule_link(url):
        lot.raw_data["start_check"] = "no_unique_supported_attachment"
        return lot
    lot.raw_data["start_check"] = "attachment_unavailable"
    try:
        with session.get(url, timeout=timeout, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                return lot
            buf = bytearray()
            for chunk in response.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > MAX_BYTES:
                    lot.raw_data["start_check"] = "attachment_too_large"
                    return lot
        lot.raw_data["start_check"] = "attachment_unreadable"
        if LOT_PDF.fullmatch(url) and not buf.startswith(b"%PDF"):
            return lot
        if not buf.startswith((b"PK", b"%PDF", b"\xd0\xcf\x11\xe0")):
            return lot
        text, _ = read_attachment(bytes(buf))
        start = document_start(text, lot.application_deadline)
        lot.raw_data["start_check"] = "schedule_unconfirmed"
    except (OSError, ValueError, KeyError, requests.RequestException, subprocess.SubprocessError,
            zipfile.BadZipFile, ElementTree.ParseError, RuntimeError):
        return lot
    if isinstance(start, datetime):
        lot.raw_data["start_check"] = "document_clock"
        lot.application_start_at = start
    elif start:
        lot.raw_data["start_check"] = "document_day"
        lot.raw_data["start_day_proof"] = {"day": start.isoformat(), "external_id": lot.external_id,
            "deadline": lot.application_deadline.isoformat(), "url": url, "sha256": hashlib.sha256(buf).hexdigest()}
    return lot


def confirmed_day(row):
    if row is None or row.source_system != "roseltorg.ru" or not row.application_deadline or row.application_start_at:
        return None
    raw = row.raw_data or {}
    proof = (raw.get("map_auction_dates_refresh") or {}).get("start_day_proof") or raw.get("start_day_proof")
    if (not isinstance(proof, dict) or proof.get("external_id") != row.external_id
            or not schedule_link(proof.get("url")) or not re.fullmatch("[a-f0-9]{64}", str(proof.get("sha256")))
            or proof.get("deadline") != row.application_deadline.isoformat()):
        return None
    try:
        day = date.fromisoformat(str(proof.get("day")))
    except ValueError:
        return None
    return day.isoformat() if day <= row.application_deadline.date() else None
