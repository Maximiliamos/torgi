"""Roseltorg sale cards. Scope facts to the numbered lot, outside recommendations."""
from collections.abc import Iterator
from datetime import datetime
import hashlib
import re
from urllib.parse import parse_qs, urlsplit

from bs4 import Tag

from bankrotai.connectors.etp_sources.common import SourceSchemaError, _category, _clean, _parse_soup
from bankrotai.connectors.etp_sources.status_normalization import _status
from bankrotai.domain import NormalizedLot


class RoseltorgExplicitNoPrice(SourceSchemaError):
    """The provider explicitly publishes no positive price for this exact lot."""


class RoseltorgUnpricedGoods(SourceSchemaError):
    """The numbered card explicitly offers movable goods without a price."""


def _standalone_furniture(title, categories, description, address):
    # The residual category alone says nothing about the asset. Only accept
    # single furniture labels followed by a model code, never free-form bundles.
    if categories != {"Иное и годные остатки (кроме автомобильных)"} or description or address:
        return False
    return bool(re.fullmatch(
        r"(?:Зонт вытяжной ЗВ [- .\d]+|Кресло лабораторное, размер сиденья \d+[хx]\d+ мм|"
        r"Шкаф ЛДСП для хранения посуды и документов|Тележка подкатная ТП [- .\d]+НРЖ\.\d+|"
        r"Тумба подкатная (?:дверочная ТПД|ящичная ТПЯ) [- .\d]+ПЛС)|"
        r"(?:Табурет лабораторный(?:\s*, диаметр сиденья \d+ мм)?|"
        r"(?:Стол (?:лабораторный(?: торцевой| островной| подкатной)?|мойка|титровальный|весовой)|"
        r"Шкаф (?:для хранения (?:посуды и документов|баллонов)|(?:зонт - )?вытяжной|"
        r"купе - лабораторный|металлический (?:одно|двух)секционный для одежды)|Стеллаж)"
        r" (?:- )?(?:СЛТд|СЛ|СМ|СТ|СВ|СО|СП|С|ШЛ|ШЗВ|ШВ|ШДБ|ШКЛ|ШМД|ШМО)"
        r"(?: ?-?СТЛ\.?)?[ .\d-]*(?:КРГ|ГРН|ПЛС(?: -ЛАБ)?|М\.5)?)", title))


def _text(node):
    return _clean(node.get_text(" ", strip=True)) if node else ""


def _primary_date_rows(scope: Tag) -> Iterator[tuple[Tag, Tag]]:
    """Read the lot's date block, including its sibling layout on the provider."""
    foreign_region = re.compile(r"(?:^|[-_])(?:recommend\w*|related\w*|card-lot|lot-card)(?:$|[-_])", re.I)
    parent = scope.parent
    if not isinstance(parent, Tag):
        return
    for node in parent.select(".data-table__title"):
        row = node.parent.parent if node.parent is not None else None
        if not isinstance(row, Tag):
            continue
        # Allow the sibling timeline but never enter the identity boundary of
        # another card, recommendations, sidebars, or page chrome.
        for owner in (row, *row.parents):
            if owner is parent or owner is scope:
                yield node, row
                break
            if (
                owner.name in {"aside", "nav", "footer", "header", "noindex"}
                or owner.has_attr("data-feature-favorite-lots-procedure-number")
                or "lot__content" in owner.get("class", [])
                or any(foreign_region.search(name) for name in owner.get("class", []))
                or owner.select_one("[data-feature-favorite-lots-procedure-number]")
            ):
                break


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


def read_schedule(client, content, url, external_id):
    from bankrotai.services.roseltorg_dates import enrich
    lot = parse_roseltorg(client.profile, content, url, external_id)
    return enrich(lot, client.session, client.timeout)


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
    # The minimum-offer tooltip is nested inside the amount on public offers.
    for tooltip in scope.select(".lot-sidebar__price-nums .lot-sidebar__min-price-link"):
        tooltip.decompose()
    prices = {_text(x.select_one(".lot-sidebar__price-nums")).replace(" ", "")
              for x in scope.select(".lot-sidebar__price") if _text(x.select_one(".lot-price__title")) == "Начальная цена"}
    categories = tags - sale
    movable = (
        len(categories) == 1 and (categories <= {
            "Грузовые автомобили", "Спецтехника", "Прочее оборудование",
            "Производственное оборудование и станки", "Тара из полимерных материалов",
            "Стройматериалы", "Строительное оборудование", "Пожарное оборудование", "Лом металлов",
        } or _standalone_furniture(title, categories, description, address))
        and not cadastres
        and not re.search(r"недвижим|земельн|здани[ея]|помещени|кадастров", title + " " + description, re.I)
    )
    if (not prices and not scope.select(".lot-sidebar__price")
            and {_text(x) for x in scope.select(".lot-item__nmc")} == {"НМЦ не указано"}):
        if not movable:
            raise RoseltorgExplicitNoPrice("Unverified Roseltorg starting price")
        raise RoseltorgUnpricedGoods("Roseltorg non-property lot explicitly has no starting price")
    if len(prices) != 1 or not re.fullmatch(r"\d{1,15}(?:,\d{2})?₽", next(iter(prices))):
        raise SourceSchemaError("Unverified Roseltorg starting price")
    price = float(prices.pop().rstrip("₽").replace(",", "."))
    badges = scope.select(".lot-sidebar__status--acceptance, .lot-sidebar__status--canceled, .lot-sidebar__status--inwork, .lot-sidebar__status--finished, .lot-sidebar__status--paused")
    if (price == 0 and len(badges) == 1
            and "lot-sidebar__status--acceptance" in badges[0].get("class", [])):
        if not movable or address:
            raise RoseltorgExplicitNoPrice("Roseltorg price or acceptance state not verified")
        raise RoseltorgUnpricedGoods("Roseltorg movable goods with an explicit zero price")
    if price <= 0 or len(badges) != 1 or not _text(badges[0]):
        raise SourceSchemaError("Roseltorg price or acceptance state not verified")
    status_text = _text(badges[0])
    # Acceptance styling can remain after the label changes. It does not
    # prove either active acceptance or a terminal sale by itself.
    if "lot-sidebar__status--paused" in badges[0].get("class", []):
        states = [c for c in badges[0].get("class", []) if c.startswith("lot-sidebar__status--")]
        if (status_text.casefold() != "приостановлена" or len(scope.select(".lot-sidebar__status")) != 1
                or states != ["lot-sidebar__status--paused"]):
            raise SourceSchemaError("Ambiguous Roseltorg pause")
        status = "paused"
    elif "lot-sidebar__status--finished" in badges[0].get("class", []):
        if (status_text.casefold() != "процедура завершена"
                or len(scope.select(".lot-sidebar__status")) != 1
                or scope.select(".lot-sidebar__status--acceptance, .lot-sidebar__status--canceled, .lot-sidebar__status--inwork")):
            raise SourceSchemaError("Ambiguous Roseltorg finished state")
        status = "closed"
    elif "lot-sidebar__status--inwork" in badges[0].get("class", []):
        if (status_text.casefold() != "работа комиссии" or len(scope.select(".lot-sidebar__status")) != 1
                or scope.select(".lot-sidebar__status--acceptance, .lot-sidebar__status--canceled")):
            raise SourceSchemaError("Ambiguous Roseltorg commission state")
        # The calendar remains readable. Commission review proves neither
        # that applications are still open nor that the lot has closed.
        status = "unknown"
    elif "lot-sidebar__status--canceled" in badges[0].get("class", []):
        if (status_text.casefold() != "процедура отменена"
                or "lot-sidebar__status--acceptance" in badges[0].get("class", [])
                or len(scope.select(".lot-sidebar__status")) != 1):
            raise SourceSchemaError("Roseltorg price or acceptance state not verified")
        status = "closed"
    else:
        observed = _status(status_text)
        status = observed if observed in {"active", "paused", "scheduled"} else "unknown"
    dates: dict[str, datetime] = {}
    labels = {"дата и время приема заявок": "start",
              "дата и время начала подачи заявок": "start",
              "дата и время начала приема заявок": "start",
              "дата и время начала аукциона": "auction",
              "дата и время окончания приема заявок": "end",
              "дата и время окончания подачи заявок": "end",
              "проведение торгов": "auction"}
    for node, row in _primary_date_rows(scope):
        name = _text(node).casefold().replace("ё", "е")
        label = labels.get(name)
        value = _text(row.select_one(".data-table__info"))
        if name in {"прием заявок", "период приема заявок"} and value.startswith("с "):
            interval = re.fullmatch(
                r"с (\d{2}\.\d{2}\.(?:\d{4}|\d{2}) \d{2}:\d{2})(?: \(МСК\))? (?:по|до|–|-) "
                r"(\d{2}\.\d{2}\.(?:\d{4}|\d{2}) \d{2}:\d{2}) \(МСК\)", value)
            if not interval or "start" in dates or "end" in dates:
                raise SourceSchemaError("Ambiguous Roseltorg interval")
            try:
                for boundary, stamp in zip(("start", "end"), interval.groups(), strict=True):
                    dates[boundary] = datetime.strptime(stamp, "%d.%m.%Y %H:%M" if len(stamp) == 16 else "%d.%m.%y %H:%M")
            except ValueError:
                raise SourceSchemaError("Invalid Roseltorg calendar clock") from None
            continue
        if name == "прием заявок" and value.startswith("до "):
            label = "end"
        if not label:
            continue
        value = value.removeprefix("с " if label == "start" else "до ")
        if label in dates or not re.fullmatch(r"\d\d\.\d\d\.(?:\d{4}|\d{2}) \d\d:\d\d \(МСК\)", value):
            raise SourceSchemaError("Ambiguous Roseltorg clock")
        try:
            fmt = "%d.%m.%Y" if len(value.split()[0]) == 10 else "%d.%m.%y"
            dates[label] = datetime.strptime(value, fmt + " %H:%M (МСК)")
        except ValueError:
            raise SourceSchemaError("Invalid Roseltorg calendar clock") from None
    if ("end" not in dates or ("start" in dates and dates["start"] >= dates["end"])
            or ("auction" in dates and dates["auction"] < dates["end"])):
        raise SourceSchemaError("Invalid Roseltorg timeline")
    rental = "Аренда" in sale
    from bankrotai.services.roseltorg_dates import LINK, LOT_PDF
    docs = {a["href"] for a in scope.select(".lot__docs-list a[href]")
            if (LINK.fullmatch(a["href"]) and re.search(r"извещени|аукционная документация", _text(a), re.I))
            or (LOT_PDF.fullmatch(a["href"]) and a["href"].rsplit("/", 1)[1] in
                {_text(a), _text(a).replace(" ", "_")})}
    return NormalizedLot(
        source="roseltorg", source_system=profile.source_id, external_id=external_id,
        title=title[:500], description=description, category="other" if rental else _category(title + " " + description),
        region_slug=None, region_name=None, address=address.group(1).strip() if address else None,
        cadastral_number=cadastres[0] if len(cadastres) == 1 else None, vin=None, area=None,
        start_price=price, current_price=None, auction_status=status, detail_level="detail",
        application_start_at=dates.get("start"), application_deadline=dates["end"], auction_at=dates.get("auction"),
        auction_timezone="Europe/Moscow", auction_type="RENT" if rental else _text(scope.select_one(".lot-sidebar__desc")),
        lot_url=url, source_url=url, platform_name=profile.platform_name, platform_code=profile.platform_code,
        procedure_number=key[0], raw_data={"typeTransaction": "RENT" if rental else "SALE",
        "source_sale_eligibility": not rental, "cadastral_numbers": cadastres, "detail_identity_verified": True,
        "detail_external_id": external_id, "detail_enrichment_status": "success", "detail_enrichment_version": 2,
        "source_status_text": status_text,
        **({"schedule_attachment": docs.pop()} if len(docs) == 1 and not rental and "start" not in dates else {}),
        "detail_evidence_sha256": hashlib.sha256(content).hexdigest(),
        "complete_source_inventory": False, "safe_for_archival": False, "reconcile_missing": False})
