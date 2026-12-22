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


def enrich(lot, session, timeout):
    url = lot.raw_data.get("schedule_attachment")
    if lot.application_start_at or not url or not LINK.fullmatch(url):
        return lot
    raw = lot.raw_data
    raw.pop("start_day_proof", None)
    for attempt in range(2):
        try:
            with session.get(url, timeout=timeout, allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raw["schedule_status"] = f"http_{response.status_code}"
                    return lot
                buf = bytearray()
                for chunk in response.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > MAX_BYTES:
                        raw["schedule_status"] = "oversize"
                        return lot
            break
        except requests.exceptions.SSLError:
            raw["schedule_status"] = "tls_error"
            return lot
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if attempt:
                raw["schedule_status"] = "transport_error"
                return lot
        except (requests.RequestException, OSError):
            raw["schedule_status"] = "request_error"
            return lot
    raw["schedule_status"] = "unreadable"
    try:
        if not buf.startswith((b"PK", b"%PDF", b"\xd0\xcf\x11\xe0")):
            return lot
        text, _ = read_attachment(bytes(buf))
        start = document_start(text, lot.application_deadline)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError,
            zipfile.BadZipFile, ElementTree.ParseError, RuntimeError):
        return lot
    raw["schedule_status"] = "verified" if start else "no_matching_dates"
    if isinstance(start, datetime):
        lot.application_start_at = start
    elif start:
        lot.raw_data["start_day_proof"] = {"day": start.isoformat(), "external_id": lot.external_id,
            "deadline": lot.application_deadline.isoformat(), "url": url, "sha256": hashlib.sha256(buf).hexdigest()}
    return lot


def confirmed_day(row):
    if row is None or row.source_system != "roseltorg.ru" or not row.application_deadline or row.application_start_at:
        return None
    raw = row.raw_data or {}
    proof = (raw.get("map_auction_dates_refresh") or {}).get("start_day_proof") or raw.get("start_day_proof")
    if (not isinstance(proof, dict) or proof.get("external_id") != row.external_id
            or not LINK.fullmatch(str(proof.get("url"))) or not re.fullmatch("[a-f0-9]{64}", str(proof.get("sha256")))
            or proof.get("deadline") != row.application_deadline.isoformat()):
        return None
    try:
        day = date.fromisoformat(str(proof.get("day")))
    except ValueError:
        return None
    return day.isoformat() if day <= row.application_deadline.date() else None


def schedule_receipt(row, detail):
    if row.source_system != "roseltorg.ru":
        return {}
    status = detail.get("schedule_status")
    result = {"schedule_status": status} if status else {}
    proof = detail.get("start_day_proof")
    if status == "transport_error" and confirmed_day(row):
        raw = row.raw_data
        old = (raw.get("map_auction_dates_refresh") or {}).get("start_day_proof") or raw.get("start_day_proof")
        if old["url"] == detail.get("schedule_attachment"):
            proof = old
    if proof:
        result["start_day_proof"] = proof
    return result
