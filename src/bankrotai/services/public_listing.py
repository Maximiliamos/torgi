from dataclasses import dataclass
from datetime import datetime

@dataclass
class PublicRealEstateLot:
    source: str
    category: str
    published_at: str
    asset_type: str
    status: str
    price: str
    title: str
    location: str
    url: str
    reference_url: str
    source_label: str
    tbankrot_status: str | None = None
    tbankrot_status_note: str | None = None
    tbankrot_status_checked_at: str | None = None

def _normalize_address_for_search(address: str, region_slug: str) -> str:
    return address

def _parse_public_date(date_text: str) -> datetime | None:
    # Очистка и замена русских месяцев
    # Сначала удаляем запятые, чтобы они не мешали парсингу
    clean_text = date_text.replace(",", "").lower().strip()

    months = {
        "января": "january", "февраля": "february", "марта": "march",
        "апреля": "april", "мая": "may", "июня": "june",
        "июля": "july", "августа": "august", "сентября": "september",
        "октября": "october", "ноября": "november", "декабря": "december"
    }
    for ru, en in months.items():
        clean_text = clean_text.replace(ru, en)

    # Пытаемся разные форматы
    for fmt in ("%d %B %Y", "%d %b %Y", "%d %m %Y"):
        try:
            return datetime.strptime(clean_text, fmt)
        except ValueError:
            continue

    # Если английский формат (напр. "16 April 2026")
    try:
        return datetime.strptime(clean_text, "%d %B %Y")
    except ValueError:
        pass

    return None

def _public_lot_from_payload(payload: dict) -> PublicRealEstateLot:
    return PublicRealEstateLot(
        source=payload.get("source", ""),
        category=payload.get("categorySlug", ""),
        published_at=payload.get("published_at_text", ""),
        asset_type=payload.get("asset_type", ""),
        status=payload.get("status", ""),
        price=payload.get("price_text", ""),
        title=payload.get("title", ""),
        location=payload.get("location", ""),
        url=payload.get("url", ""),
        reference_url=payload.get("reference_url", ""),
        source_label=payload.get("sourceLabel", ""),
        tbankrot_status=payload.get("tbankrot_status"),
        tbankrot_status_note=payload.get("tbankrot_status_note"),
        tbankrot_status_checked_at=payload.get("tbankrot_status_checked_at")
    )
