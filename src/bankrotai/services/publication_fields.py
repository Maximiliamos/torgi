"""Field-level audit of active publications, independent of successful HTTP requests."""
import re
import json
from datetime import datetime, timezone
from typing import Any
from collections import Counter, defaultdict
from urllib.parse import parse_qsl, urlsplit
from sqlalchemy import case, or_, select
from bankrotai.db import SourceLot as S

PAUSED = ("tbankrot.ru", "fedresurs.ru")
RECEIPT = "map_auction_dates_refresh"
LABELS = {
    "notice": "Извещение о предоставлении, нет цены продажи",
    "price_not_announced": "Продажа без объявления цены (форма подтверждена)",
    "schedule": "Форма торгов без отдельной даты",
    "zero": "В карточке указана нулевая начальная цена",
    "excluded": "Цена найдена, запись исключена фильтром продаж",
    "lost": "Значение найдено, требуется сверка записи",
    "access": "Доступ ограничен, требуется повтор",
    "identity": "В каталоге процедура без подтверждённого номера лота",
    "conflict": "Противоречивые даты",
    "unavailable": "Карточка недоступна",
    "parser": "Ошибка разбора карточки",
    "linked": "Отдельная дата подтверждена в связанной публикации",
    "direct": "Подтверждена прямая продажа без аукциона",
    "review": "Причина не установлена, проверить карточку и документы",
}
RESOLVED = {"linked", "direct", "notice", "schedule", "zero", "excluded", "price_not_announced"}


def receipt_for(row, raw):
    r = raw.get(RECEIPT)
    if (isinstance(r, dict) and r.get("version") == 1 and r.get("external_id") == row.external_id
            and r.get("source_system") == row.source_system and r.get("source_lot_id") == row.id):
        return r
    return {}


def _rad_unannounced_price(row, receipt):
    """No price is applicable only for a proven exact native no-price sale."""
    if (row.source_system != "lot-online.ru"
            or row.auction_type != "Продажа без объявления цены"
            or receipt.get("observed_auction_type") != row.auction_type
            or receipt.get("outcome") not in {"completed", "no_date_found"}
            or receipt.get("positive_price_seen") is not False
            or receipt.get("sales_deferred") is not False
            or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("sha256", "")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("schema_fingerprint", "")))):
        return False
    match = re.fullmatch(r"lot-online:([1-9][0-9]*)", row.external_id)
    if not match:
        return False
    url = f"https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id={match[1]}"
    return (getattr(row, "lot_url", None) == url
            and all(receipt.get(key) == url for key in ("source_url", "detail_url", "requested_url"))
            and row.start_price is None and row.current_price is None)

def reasons(row, raw):
    r = receipt_for(row, raw)
    verified = isinstance(r.get("sha256"), str) and len(r["sha256"]) == 64
    fallback = {"publication_unavailable": "unavailable", "source_access_error": "access",
                "schema_mismatch": "parser"}.get(r.get("outcome") if isinstance(r.get("outcome"), str) else "", "review")
    if row.source_system == "aukcioncenter.ru" and raw.get("trade_level_listing") is True and raw.get("individual_lot_identity_verified") is False:
        fallback = "identity"
    if row.source_system == "sistematorg.com" and re.fullmatch(r"sistematorg[.]com:[0-9]+", row.external_id):
        fallback = "identity"
    if not any(v and v > 0 for v in (row.start_price, row.current_price)):
        price = fallback
        if row.source_system == "torgi.gov.ru" and row.auction_type == "Сообщение о предоставлении (реализации)" and verified:
            price = "notice"
        elif verified and _rad_unannounced_price(row, r):
            price = "price_not_announced"
        elif verified and row.source_system == "bidexpert.ru":
            if r.get("initial_price_state") == "zero":
                price = "zero"
            elif r.get("initial_price_state") == "positive":
                price = "excluded" if raw.get("source_sale_eligibility") is False else "lost"
        elif verified and r.get("positive_price_seen") is True:
            price = "lost"
        yield "price", price
    if row.auction_at is None:
        date = fallback
        if "auction_at" in (r.get("conflicting_date_fields") or []):
            date = "conflict"
        elif verified and "auction_at" in (r.get("observed_fields") or []):
            date = "lost"
        elif verified and ((r.get("auction_at_applicable") is False
                            and "auction_at" in (r.get("not_applicable_date_fields") or []))
                           or r.get("observed_auction_type") == "Прямая продажа"):
            date = "schedule"
        elif (raw.get("chrome_verified") is True and row.auction_type in {"Публичное предложение", "public_offer"}
              and (raw.get("price_period") or raw.get("source_schedule"))):
            date = "schedule"
        yield "date", date


def gaps(session):
    keys = (RECEIPT, "source_sale_eligibility", "trade_level_listing", "individual_lot_identity_verified",
            "chrome_verified", "price_period", "source_schedule")
    query = select(S.id, S.external_id, S.source_system, S.auction_type, S.start_price, S.current_price,
                   S.auction_at, S.lot_url, S.raw_data[RECEIPT].label(RECEIPT),
                   *(case((S.source_system.in_(sources), S.raw_data[key])).label(key)
                     for key, sources in zip(keys[1:], [("bidexpert.ru",), ("aukcioncenter.ru",),
                         ("aukcioncenter.ru",), ("electro-torgi.ru", "sberbank-ast.ru"),
                         ("electro-torgi.ru",), ("sberbank-ast.ru",)], strict=True))).where(
        S.is_active.is_(True), S.is_archived.is_(False), S.source_system.not_in(PAUSED),
        or_(S.auction_at.is_(None), (S.start_price.is_(None) | (S.start_price <= 0))
            & (S.current_price.is_(None) | (S.current_price <= 0))))
    inspect_dates = []
    access_dates = []
    for row in session.execute(query.execution_options(yield_per=200)):
        for field, reason in reasons(row, row._mapping):
            if field == "date" and reason == "access" and row.source_system in {"nistp.ru", "m-ets.ru"}:
                access_dates.append(row.id)
            elif field == "date" and reason in {"review", "identity"}:
                inspect_dates.append(row.id)
            else:
                yield row, field, reason
    from bankrotai.services.source_auction_facts import auction_timing_kind, source_auction_date
    from bankrotai.services.retained_period_only import retained_period_only
    for offset in range(0, len(access_dates), 250):
        for item in session.scalars(select(S).where(S.id.in_(access_dates[offset:offset+250]))):
            if item.auction_at is not None or not item.is_active or item.is_archived:
                continue
            raw = item.raw_data or {}
            reason = "schedule" if retained_period_only(item, raw, receipt_for(item, raw)) else "access"
            yield item, "date", reason
    for offset in range(0, len(inspect_dates), 250):
        for item in session.scalars(select(S).where(S.id.in_(inspect_dates[offset:offset+250]))):
            if item.auction_at is not None or not item.is_active or item.is_archived:
                continue
            kind = auction_timing_kind(item)
            reason = "review"
            if source_auction_date(item, "auction_at") is not None:
                reason = "linked"
            elif kind == "direct_sale":
                reason = "direct"
            elif kind in {"minimum_price", "sealed_bids", "public_offer", "notice"}:
                reason = "schedule"
            elif item.source_system == "sistematorg.com" and item.external_id.count(":") == 1:
                reason = "schedule" if re.match(r"^\d{3,9}-(ОТПП|ЗТПП)\b", item.description or "") else "identity"
            elif (item.raw_data or {}).get("trade_level_listing") is True:
                reason = "identity"
            yield item, "date", reason


FIELD_SAMPLE_LIMIT = 10


def _sample_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or any(re.search(r"token|session|password|secret|auth|signature|key", key, re.I)
                       for key, _ in parse_qsl(parsed.query, keep_blank_values=True))):
            return None
    except ValueError:
        return None
    return value


# Additional page payload is globally bounded. The full audit counts never stop
# when the diagnostic identity list reaches its limits.
FIELD_PAGE_MAX_ROWS = 5_000
FIELD_PAGE_MAX_BYTES = 400_000


def _field_quality(session, collect_pages):
    """One existing audit pass; pages and counts travel in the same cached snapshot."""
    snapshot_at = datetime.now(timezone.utc).isoformat()
    counts: dict[str, Counter] = defaultdict(Counter)
    samples: dict[tuple[str, str, str], list] = defaultdict(list)
    pages: dict[tuple[str, str, str], list] = defaultdict(list)
    stored = size = 0
    for row, field, reason in gaps(session):
        counts[row.source_system][field, reason] += 1
        if reason not in RESOLVED:
            key = row.source_system, field, reason
            if not isinstance(row.external_id, str) or len(row.external_id) > 512:
                continue
            items = samples[key]
            if len(items) < FIELD_SAMPLE_LIMIT or collect_pages and stored < FIELD_PAGE_MAX_ROWS:
                item = {"source_lot_id": row.id, "external_id": row.external_id,
                        "lot_url": _sample_url(row.lot_url)}
                if len(items) < FIELD_SAMPLE_LIMIT:
                    items.append(item)
                if collect_pages and stored < FIELD_PAGE_MAX_ROWS:
                    row_size = len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
                    if size + row_size <= FIELD_PAGE_MAX_BYTES:
                        pages[key].append(item)
                        stored += 1
                        size += row_size
    result = []
    for source, counter in sorted(counts.items()):
        for (field, reason), n in counter.most_common():
            key = source, field, reason
            record = {"source": source, "field": field, "reason": LABELS[reason], "reason_code": reason,
                      "count": n, "open": reason not in RESOLVED, "sample": samples.get(key, [])}
            if collect_pages and record["open"]:
                rows = sorted(pages.get(key, []), key=lambda item: item["source_lot_id"])
                record.update({"page_items": rows, "page_items_complete": len(rows) == n})
            result.append(record)
    payload: dict[str, Any] = {"publication_fields": result}
    if collect_pages:
        payload["publication_fields_snapshot_at"] = snapshot_at
    return payload


def field_quality(session):
    return _field_quality(session, False)["publication_fields"]


def field_quality_with_pages(session):
    return _field_quality(session, True)
