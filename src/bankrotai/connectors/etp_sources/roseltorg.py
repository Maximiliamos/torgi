"""Roseltorg sale cards. Scope facts to the numbered lot, outside recommendations."""
from datetime import datetime
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

from bankrotai.connectors.etp_sources.common import SourceSchemaError, _category, _clean, _parse_soup
from bankrotai.domain import NormalizedLot


def _text(node):
    return _clean(node.get_text(" ", strip=True)) if node else ""


def has_next(content, page):
    soup = _parse_soup(content)
    navigation = soup.select(".search-category__pagination nav.pagination")
    if len(navigation) != 1:
        raise SourceSchemaError("Roseltorg pager missing or ambiguous")
    nav = navigation[0]
    active = nav.select(".pagination__link--active")
    if len(active) != 1 or _text(active[0]).split()[-1:] != [str(page)]:
        raise SourceSchemaError("Roseltorg page number mismatch")
    buttons = nav.select(".pagination__btn--next")
    if not buttons:
        if any(int(n) > page for link in nav.select("button.pagination__link")
               for n in re.findall(r"\d+", _text(link))):
            raise SourceSchemaError("Roseltorg next page unverified")
        return False
    url = buttons[0].get("data-href", "")
    if len(buttons) != 1 or not url.startswith("?") or parse_qs(urlsplit(url).query).get("page") != [str(page)]:
        raise SourceSchemaError("Invalid zero-based Roseltorg next page")
    return True


def parse_roseltorg(profile, content, url, external_id):
    soup = _parse_soup(content)
    match = profile.lot_url_re.search(url)
    nodes = soup.select(".lot__content > [data-feature-favorite-lots-procedure-number]")
    if len(nodes) != 1 or not match:
        raise SourceSchemaError("Roseltorg lot evidence missing")
    key = (nodes[0].get("data-feature-favorite-lots-procedure-number"),
           nodes[0].get("data-feature-favorite-lots-lot-number"))
    if key != match.groups() or external_id != f"roseltorg.ru:{key[0]}-{key[1]}":
        raise SourceSchemaError("Roseltorg lot identity mismatch")
    scope = nodes[0].parent
    titles = scope.select("h1.lot__title-text")
    tags = {_text(a) for a in scope.select(".lot__category")}
    sale = tags & {"Покупка", "Аренда"}
    if len(sale) != 1 or len(titles) != 1 or not _text(titles[0]):
        raise SourceSchemaError("Unverified Roseltorg transaction or subject")
    title = _text(titles[0])
    description = _text(scope.select_one(".lot__text"))
    address = re.match(r"Месторасположение:\s*([^;]+)", description)
    cadastres = list(dict.fromkeys(re.findall(r"\b\d{2}:\d{2}:\d{6,7}:\d{1,10}\b",
        " ".join([title, description, *(_text(x) for x in scope.select(".field-copyable"))]))))
    prices = {_text(x.select_one(".lot-sidebar__price-nums")).replace(" ", "")
              for x in scope.select(".lot-sidebar__price") if _text(x.select_one(".lot-price__title")) == "Начальная цена"}
    if len(prices) != 1 or not re.fullmatch(r"\d{1,15}(?:,\d{2})?₽", next(iter(prices))):
        raise SourceSchemaError("Unverified Roseltorg starting price")
    price = float(prices.pop().rstrip("₽").replace(",", "."))
    if price <= 0 or not scope.select_one(".lot-sidebar__status--acceptance"):
        raise SourceSchemaError("Roseltorg price or acceptance state not verified")
    dates: dict[str, datetime] = {}
    labels = {"дата и время приема заявок": "start",
              "дата и время окончания приема заявок": "end",
              "дата и время окончания подачи заявок": "end",
              "проведение торгов": "auction"}
    for node in soup.select(".data-table__title"):
        name = _text(node).casefold().replace("ё", "е")
        label = labels.get(name)
        if name == "прием заявок" and _text(node.parent.parent.select_one(".data-table__info")).startswith("до "):
            label = "end"
        if not label:
            continue
        value = _text(node.parent.parent.select_one(".data-table__info")).removeprefix("до ")
        if label in dates or not re.fullmatch(r"\d\d\.\d\d\.\d\d \d\d:\d\d \(МСК\)", value):
            raise SourceSchemaError("Ambiguous Roseltorg clock")
        dates[label] = datetime.strptime(value, "%d.%m.%y %H:%M (МСК)")
    if ("end" not in dates or ("start" in dates and dates["start"] >= dates["end"])
            or ("auction" in dates and dates["auction"] < dates["end"])):
        raise SourceSchemaError("Invalid Roseltorg timeline")
    rental = "Аренда" in sale
    return NormalizedLot(
        source="roseltorg", source_system=profile.source_id, external_id=external_id,
        title=title[:500], description=description, category="other" if rental else _category(title + " " + description),
        region_slug=None, region_name=None, address=address.group(1).strip() if address else None,
        cadastral_number=cadastres[0] if cadastres else None, vin=None, area=None,
        start_price=price, current_price=None, auction_status="active", detail_level="detail",
        application_start_at=dates.get("start"), application_deadline=dates["end"], auction_at=dates.get("auction"),
        auction_timezone="Europe/Moscow", auction_type="RENT" if rental else _text(scope.select_one(".lot-sidebar__desc")),
        lot_url=url, source_url=url, platform_name=profile.platform_name, platform_code=profile.platform_code,
        procedure_number=key[0], raw_data={"typeTransaction": "RENT" if rental else "SALE",
        "source_sale_eligibility": not rental, "cadastral_numbers": cadastres, "detail_identity_verified": True,
        "detail_external_id": external_id, "detail_enrichment_status": "success", "detail_enrichment_version": 2,
        "detail_evidence_sha256": hashlib.sha256(content).hexdigest(),
        "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False})
