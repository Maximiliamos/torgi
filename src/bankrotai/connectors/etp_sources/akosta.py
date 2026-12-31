"""A-KOSTA public JSF catalogue and exact card parser.

Only the anonymous, selected application-reception catalogue is walked.
A native card and its linked notice are required for auction timing.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from dataclasses import dataclass
from hashlib import sha256
from datetime import datetime
from typing import Any, NoReturn
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

from bankrotai.connectors.transient_http import read_with_dns_retry
from bankrotai.connectors.base import ConnectorHealth, ConnectorPage
from bankrotai.connectors.etp_sources.common import EtpSearchFilters, HtmlEtpConnector, SourceAccessError, SourceSchemaError
from bankrotai.connectors.etp_sources.asset_classification import classify_etp_category
from bankrotai.domain import NormalizedLot
from bankrotai.connectors.etp_sources.status_normalization import _status

SOURCE = "akosta.info"
HOST = "www.akosta.info"
LISTING = f"https://{HOST}/akosta/lots.xhtml"
CARD = f"https://{HOST}/akosta/lotCard.xhtml"
SCOPE = "akosta_acceptance_v1"
PAGE_SIZE = 50
GAP_SECONDS = 3.0
TABLE = "formMain:lotListTable"
ACTIVE = "идет прием заявок"
_CLOCK = re.compile(r"\b\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}(?::\d{2})?\b")
_NOTICE = re.compile(r"\d{1,9}-[А-ЯЁ]{3,5}")
_CAD = re.compile(r"(?<!\d)\d{2}:\d{1,3}:\d{5,9}:\d{1,9}(?!\d)")
_TOKEN = re.compile(r"[0-9A-Fa-f]{24,128}")
_LOCK = threading.RLock()
_last_request = 0.0


class AkostaAssetConflict(SourceSchemaError):
    """An exact individual card has mutually inconsistent asset classes."""

    def __init__(self, external_id: str):
        super().__init__(f"{SOURCE}: asset classifier contradicts exact lot description")
        self.external_id = external_id


def fail(reason: str) -> NoReturn:
    raise SourceSchemaError(f"{SOURCE}: {reason}")


def norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def txt(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split())


def clock(value: str) -> datetime:
    value = " ".join(value.split())
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    fail("invalid source date")


def clocks(value: str) -> list[datetime]:
    return [clock(x) for x in _CLOCK.findall(value)]


def money(value: str) -> float | None:
    m = re.search(r"(\d[\d\s]*[.,]\d{2})\s*руб", value, re.I)
    return float(re.sub(r"\s+", "", m[1]).replace(",", ".")) if m else None


def source_url(value: str, expected: str) -> str:
    p = urlsplit(value)
    if p.scheme != "https" or p.hostname != HOST or p.username or p.password or p.port not in (443, None) or p.fragment:
        raise SourceAccessError(f"{SOURCE}: unsafe public navigation")
    if ";" in p.path and not re.fullmatch(re.escape(expected)+r";jsessionid=[A-Za-z0-9._-]+",p.path):
        fail("unrecognized session path suffix")
    if p.path.split(";")[0] != expected:
        raise SourceAccessError(f"{SOURCE}: unexpected public navigation")
    if expected in ("/akosta/lotCard.xhtml", "/akosta/auctionCard.xhtml"):
        q = parse_qs(p.query, strict_parsing=True)
        if set(q) != {"parm"} or len(q["parm"]) != 1 or not _TOKEN.fullmatch(q["parm"][0]):
            fail("invalid public card identity")
        return f"https://{HOST}{expected}?{urlencode({'parm':q['parm'][0]})}"
    if p.query:
        fail("unexpected catalogue parameters")
    return f"https://{HOST}{expected}"


@dataclass(frozen=True)
class Row:
    notice: str
    number: int
    title: str
    kind: str
    start: datetime | None
    auction: datetime | None
    price: float | None
    link: str

    @property
    def key(self):
        return self.notice, self.number


def rows_from(nodes, *, first: int, total: int) -> list[Row]:
    result: list[Row] = []
    for row in nodes:
        cells = row.find_all("td", recursive=False)
        if len(cells) != 10 or row.get("data-ri") != str(first + len(result)):
            fail("catalogue row index or schema mismatch")
        t = [txt(x) for x in cells]
        if not _NOTICE.fullmatch(t[0]) or not t[3].isdigit() or int(t[3]) < 1 or norm(t[8]) != ACTIVE:
            fail("catalogue row identity/status differs from selected filter")
        link = cells[4].select_one("a[id$=':lotOpenCardLink']")
        if not link or link.get("id") != f"{TABLE}:{first+len(result)}:lotOpenCardLink":
            fail("exact row detail link unavailable")
        result.append(Row(t[0], int(t[3]), t[4], t[2], clock(t[5]) if t[5] else None,
                          clock(t[6]) if t[6] else None, money(t[7]), link["id"]))
    if len(result) != min(PAGE_SIZE, max(0, total-first)) or len({r.key for r in result}) != len(result):
        fail("catalogue count or duplicate identity")
    return result


def filtered_catalogue(doc):
    f = doc.select_one("form#formMain")
    if not f:
        fail("catalogue form absent")
    selected = [norm(txt(x)) for x in f.select("[id$='stateTable_data'] > tr") if x.select_one("input[checked]")]
    if selected != [ACTIVE]:
        fail("application-reception filter not proven")
    table = f.select_one(f"[id='{TABLE}']")
    if table is None:
        fail("catalogue table absent")
    current = table.select_one(".ui-paginator-current")
    if current is None:
        fail("native paginator absent")
    m = re.fullmatch(r"\(Отображается\s+(\d+)\s*-\s*(\d+)\s+из\s+(\d+),\s*Страница:\s*(\d+)/(\d+)\)", txt(current))
    if not m:
        fail("unrecognized native total")
    first,end,total,page,pages = map(int,m.groups())
    if page != 1 or pages != max(1,(total+PAGE_SIZE-1)//PAGE_SIZE) or first != (1 if total else 0) or end != min(total,PAGE_SIZE):
        fail("native initial page disagrees with total")
    body = table.select_one(f"tbody[id='{TABLE}_data']")
    if body is None:
        fail("native catalogue body absent")
    if total == 0:
        if not body.select_one("tr.ui-datatable-empty-message"):
            fail("zero result is not explicitly proven")
        return f,total,[]
    return f,total,rows_from(body.find_all("tr",recursive=False), first=0,total=total)


def field(doc, label: str, *, required=False) -> str:
    labels = [x for x in doc.select(".form-item > label") if norm(txt(x)).rstrip(":")==norm(label).rstrip(":")]
    if len(labels) != 1:
        if required or labels:
            fail("missing or ambiguous labeled detail field")
        return ""
    # No scripts or unrelated blocks enter the normalized record.
    parent = BeautifulSoup(str(labels[0].parent),"html.parser")
    for x in parent.select("label,script,style"): x.decompose()
    return txt(parent)


def kind(value: str) -> str:
    value = norm(value)
    if "публичного предложения" in value: return "public_offer"
    if "аукцион" in value: return "auction"
    if "конкурс" in value: return "competition"
    fail("unknown sale form")


def sealed_form(value: str) -> bool:
    # Native A-KOSTA catalogue and notice labels, not arbitrary title text.
    return norm(value) in {
        "открытый аукцион с закрытой формой подачи предложений",
        "продажа имущества банкротов. открытый аукцион с закрытой формой подачи предложений",
        "продажа имущества банкротов. открытый аукцион с закрытой формой подачи предложений, закрытый по форме подачи предложений по цене.",
    }


PERIOD_TABLE = "formMain:dataRSList"


def period_table(doc):
    required = ["дата начала действия периода","дата окончания действия периода","стоимость","сумма задатка","дата окончания приема задатка"]
    tables = [t for t in doc.find_all("table") if [norm(txt(x)) for x in t.select(":scope > thead > tr > th")] == required]
    if len(tables) != 1:
        fail("public-offer price schedule absent or ambiguous")
    return tables[0]


def parse_period_rows(rows, periods=None) -> list[dict[str, Any]]:
    periods = [] if periods is None else list(periods)
    for r in rows:
        cols=[txt(x) for x in r.find_all("td",recursive=False)]
        if len(cols)!=5: fail("malformed public-offer period")
        b,e,p,dep,dd=clock(cols[0]),clock(cols[1]),money(cols[2]),money(cols[3]),clock(cols[4])
        if b>=e or p is None or dep is None or (periods and b<datetime.fromisoformat(periods[-1]["ends_at"])):
            fail("invalid or overlapping public-offer period")
        periods.append({"starts_at":b.isoformat(),"ends_at":e.isoformat(),"price":p,"deposit_amount":dep,"deposit_deadline":dd.isoformat()})
    if not periods: fail("empty public-offer schedule")
    return periods


def validate_period_deposit_scope(periods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Some native public offers repeat one final deposit cutoff on every row.

    Never turn that global cutoff into a separate deadline for an earlier price
    period. Accept only the exact common value equal to the final period end.
    Any other outside-period value remains unproven.
    """
    if not periods:fail("empty public-offer schedule")
    within=all(p["starts_at"]<=p["deposit_deadline"]<=p["ends_at"] for p in periods)
    if within:return periods
    final=periods[-1]["ends_at"]
    if not all(p["deposit_deadline"]==final and p["starts_at"]<=final for p in periods):
        fail("unproven price schedule deposit deadline scope")
    return [{**p,"deposit_deadline_scope":"offer"} for p in periods]


def parse_periods(doc) -> list[dict[str, Any]]:
    t=period_table(doc)
    periods=parse_period_rows(t.select(":scope > tbody > tr"))
    wrapper=t.find_parent("div",class_="ui-datatable")
    if wrapper is not None:
        pager=wrapper.select_one(".ui-paginator-current")
        if pager is None and wrapper.select_one(".ui-paginator"):
            fail("unproven price schedule paginator")
        if pager is not None:
            native=re.fullmatch(r"\(отображение\s+(\d+)\s*-\s*(\d+)\s+из\s+(\d+),\s*страница:\s*(\d+)/(\d+)\)",norm(txt(pager)))
            exact_count=bool(native and tuple(map(int,native.groups()))==(1,len(periods),len(periods),1,1))
            single_page=(txt(pager)=="(1 of 1)" and
                wrapper.select_one(".ui-paginator-next.ui-state-disabled") is not None and
                wrapper.select_one(".ui-paginator-last.ui-state-disabled") is not None and
                wrapper.select_one(".ui-paginator-page.ui-state-active") is not None)
            if not exact_count and not single_page:
                fail("public-offer price schedule not exhausted")
    return validate_period_deposit_scope(periods)


def indexed_period_rows(rows, *, first: int, maximum: int, seen: set[str]):
    """The native schedule indexes and stable row keys must cover every period."""
    if not 1<=len(rows)<=maximum:
        fail("unexpected price schedule page size")
    for index,row in enumerate(rows,first):
        key=row.get("data-rk")
        if row.get("data-ri")!=str(index) or not isinstance(key,str) or not re.fullmatch(r"[0-9]+",key) or key in seen:
            fail("price schedule row index or identity changed")
        seen.add(key)
    return rows


def exact_land_overrides_vehicle_classifier(classifier: str, title: str, description: str, listing_title: str | None) -> bool:
    """A native vehicle classifier can be wrong: require independent exact land evidence."""
    from bankrotai.services.asset_category import explicit_nonproperty_category, primary_object_title
    label="банкротство / материальные активы / средства транспортные / автомобили"
    primary=norm(primary_object_title(title))
    listed=norm(primary_object_title(listing_title)) if listing_title else primary
    land=re.compile(r"^земельн\w*\s+участ(?:ок|ка)\b",re.I)
    text=title+" "+description
    # The exact native 8944-ОТПП lot 1 names a fractional land interest:
    # both title and complete asset description state the same 3/4 share.
    # Resolve the category contradiction, but leave the share-exclusion
    # policy intact; this is not permission to publish the asset on the map.
    share = re.compile(r"^([1-9]\d{0,7})\s*/\s*([1-9]\d{0,7})\s+доли\s+на\s+земельный\s+участок\b")
    stated = re.findall(r"\bразмер\s+доли\s*:\s*([1-9]\d{0,7})\s*/\s*([1-9]\d{0,7})\b", norm(description))
    primary_share, listed_share = share.match(primary), share.match(listed)
    fraction_ok = bool(primary_share and listed_share
        and primary_share.groups() == listed_share.groups()
        and stated == [primary_share.groups()]
        and int(primary_share[1]) < int(primary_share[2])
        and land.search(norm(description))
        and len(re.findall(r"\bземельн\w*\s+участ(?:ок|ка)\b", description, re.I)) == 1
        and not re.search(r"\b(?:жилой\s+дом|квартира|гараж|строение|помещение|сооружение|оборудование)\w*\b", text, re.I))
    return bool(norm(classifier)==label and ((land.search(primary) and land.search(listed)) or fraction_ok)
                and re.search(r"\bземельн\w*\s+участ(?:ок|ка)\b",description,re.I)
                and classify_etp_category(title)==classify_etp_category(description)=="land"
                and len(set(_CAD.findall(text)))==1 and not explicit_nonproperty_category(title)
                and not re.search(r"\b(?:vin|автомобил\w*|транспортн\w*\s+средств\w*)\b",text,re.I))


def parse_lot(doc, notice_doc, url: str, expected: Row | None=None, external_id: str | None=None, *, verified_periods: list[dict[str, Any]] | None=None):
    url=source_url(url,"/akosta/lotCard.xhtml")
    token=parse_qs(urlsplit(url).query)["parm"][0]
    h=doc.select_one(".header-block-title")
    m=re.fullmatch(r"Лот №\s*(\d+)\s*\(извещение №\s*(\d+-[А-ЯЁ]{3,5})\)",txt(h)) if h else None
    if not m: fail("native individual lot header missing")
    number,notice=int(m[1]),m[2]
    ident=f"{SOURCE}:{notice}:{number}:{token}"
    if external_id and ident!=external_id: fail("native detail identity mismatch")
    if expected and expected.key!=(notice,number): fail("listing and detail identity mismatch")
    header=notice_doc.select_one(".header-block-title")
    if not header or not re.match(r"Извещение №\s*"+re.escape(notice)+r"(?:\s|$)",txt(header)):
        fail("linked notice identity mismatch")
    title=field(doc,f"Лот № {number}",required=True)
    description=field(doc,"Предмет торгов (полностью)",required=True)
    classifier=field(doc,"Классификатор товара, работ, услуг",required=True)
    category=classify_etp_category(classifier)
    inferred=classify_etp_category(title+" "+description)
    classification_correction=None
    if category=="other": category=inferred
    elif inferred not in ("other",category) and not ({category,inferred}<={"real_estate","land","parking"}):
        if category=="vehicle" and inferred=="land" and exact_land_overrides_vehicle_classifier(classifier,title,description,expected.title if expected else None):
            category="land"
            classification_correction="native_vehicle_label_contradicted_by_exact_land_and_cadastre"
        else:
            raise AkostaAssetConflict(ident)
    lot_form=field(doc,"Вид торгов",required=True)
    notice_form=field(notice_doc,"Вид торгов",required=True)
    form=kind(lot_form)
    if expected and kind(expected.kind)!=form: fail("listing sale form mismatch")
    if kind(notice_form)!=form: fail("notice sale form mismatch")
    sealed = sealed_form(lot_form) and sealed_form(notice_form)
    if expected and sealed_form(expected.kind)!=sealed:
        fail("listing and detail closed-bid form differ")
    start,end=None,None
    dates=clocks(field(notice_doc,"Период приема заявок"))
    if len(dates)==2 and dates[0]<=dates[1]: start,end=dates
    else: fail("missing or ambiguous application period")
    auction=None
    sealed_timing=None
    if form=="auction":
        auction_field=field(notice_doc,"Дата и время начала аукциона")
        dates=clocks(auction_field)
        if sealed and not auction_field:
            result=clocks(field(notice_doc,"Дата и время подведения итогов",required=True))
            if (not notice.endswith("-ОАЗФ") or start is None or end is None or start>=end
                    or len(result)!=1 or result[0]<end or (expected and expected.auction is not None)):
                fail("closed-bid result is not independently proven")
            # The results meeting is not a separate bidding start.
            sealed_timing={"external_id":ident,"native_notice":notice,"native_lot":number,
                           "lot_form":lot_form,"notice_form":notice_form,"start":start.isoformat(),
                           "deadline":end.isoformat(),"result_at":result[0].isoformat()}
            form="sealed_bids"
        else:
            if len(dates)!=1 or start is None or end is None or dates[0]<end: fail("invalid auction timing")
            auction=dates[0]
    if expected and expected.start and start and expected.start!=start: fail("catalogue start contradicts notice")
    if expected and form=="auction" and expected.auction and expected.auction!=auction: fail("catalogue auction contradicts notice")
    periods=(verified_periods if verified_periods is not None else parse_periods(doc)) if form=="public_offer" else None
    if periods and start and datetime.fromisoformat(periods[0]["starts_at"])<start: fail("period before application window")
    if periods and end and datetime.fromisoformat(periods[-1]["ends_at"])>end: fail("period after application window")
    offer_deposit_deadline=None
    if periods and periods[0].get("deposit_deadline_scope")=="offer":
        offer_deposit_deadline=periods[0]["deposit_deadline"]
        if end is None or datetime.fromisoformat(offer_deposit_deadline)!=end:
            fail("global deposit cutoff disagrees with application window")
    region=field(doc,"Место нахождения имущества, поставки товаров и услуг") or None
    cad=list(dict.fromkeys(_CAD.findall(title+" "+description)))
    amount=money(field(doc,"Начальная стоимость",required=True))
    if amount is None: fail("initial price unavailable")
    address=None
    maddr=re.search(r"\bадрес\s*:\s*([^;\n]+)",description,re.I)
    if maddr: address=maddr[1][:500]
    area=None
    ma=re.search(r"площад[ьюи]*\s*[:=]?\s*(\d[\d ]*(?:[.,]\d+)?)(?:\s*\+\s*/\s*-\s*\d[\d ]*(?:[.,]\d+)?)?\s*(?:кв\.?\s*м|м²)",description,re.I)
    if ma: area=float(ma[1].replace(" ","").replace(",","."))
    status=norm(txt(h.parent))
    active=ACTIVE in status
    if expected and not active: fail("listing/detail acceptance status changed")
    current=None
    current_deposit=money(field(doc,"Сумма задатка"))
    deposit_clocks=clocks(field(notice_doc,"Дата и время окончания приема задатка"))
    if len(deposit_clocks)>1:fail("ambiguous deposit deadline")
    deposit_deadline=deposit_clocks[0] if deposit_clocks else None
    next_price=next_at=None
    if periods:
        now=datetime.now(ZoneInfo("Europe/Moscow")).replace(tzinfo=None)
        for period in periods:
            if datetime.fromisoformat(period["starts_at"])<=now<datetime.fromisoformat(period["ends_at"]):
                current=period["price"]
                current_deposit=period["deposit_amount"]
                deposit_deadline=(None if period.get("deposit_deadline_scope")=="offer" and period["deposit_deadline"]>period["ends_at"]
                                  else datetime.fromisoformat(period["deposit_deadline"]))
                break
        upcoming=next((x for x in periods if datetime.fromisoformat(x["starts_at"])>now),None)
        if upcoming: next_price,next_at=upcoming["price"],datetime.fromisoformat(upcoming["starts_at"])
    else: current=amount
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import PROOF, movable_receipt
    movable = (movable_receipt(external_id=ident,url=url,title=title,description=description,
        classifier=classifier,cadastral_number=cad[0] if cad else None,address=address,category=category)
        if expected is None or norm(expected.title)==norm(title) else None)
    return NormalizedLot(external_id=ident,source="akosta",source_system=SOURCE,title=title[:500],
        description=description[:5000],category=category,region_slug=None,region_name=region,
        address=address,cadastral_number=cad[0] if len(cad)==1 else None,vin=None,area=area,
        start_price=amount,current_price=current,auction_status="active" if active else _status(status),
        lot_url=url,source_url=url,detail_level="detail",raw_data={"native_notice":notice,"native_lot":number,"source_scope":SCOPE,"classifier":classifier,"classification_correction":classification_correction,"offer_deposit_deadline":offer_deposit_deadline,"public_offer_schedule":periods,"akosta_sealed_timing_v1":sealed_timing,**({PROOF:movable} if movable else {})},
        platform_name="А-КОСТА",platform_code="akosta",procedure_number=notice,notice_number=notice,
        application_start_at=start,application_deadline=end,auction_at=auction,auction_type=form,
        auction_timezone="Europe/Moscow",public_offer_schedule=periods,next_interval_price=next_price,next_price_reduction_at=next_at,deposit_amount=current_deposit,
        deposit_deadline=deposit_deadline,
        auction_step_amount=money(field(doc,"Шаг аукциона")))


def form_data(form, selected: str | None=None):
    d={}
    for el in form.select("input[name],select[name],textarea[name]"):
        if el.has_attr("disabled"): continue
        name=el["name"];t=el.get("type","").lower()
        if t in {"submit","button","file","reset","image"}:continue
        if t in {"checkbox","radio"} and not el.has_attr("checked") and name!=selected:continue
        if el.name=="select":
            option=el.select_one("option[selected]") or el.select_one("option")
            d[name]=option.get("value",txt(option)) if option else ""
        elif el.name=="textarea":d[name]=el.get_text()
        else:d[name]=el.get("value","on" if t in {"checkbox","radio"} else "")
    if not d.get("javax.faces.ViewState"): fail("fresh JSF view state missing")
    return d


class AkostaConnector(HtmlEtpConnector):
    safe_for_reconciliation=False
    capabilities=frozenset({"search","fetch_lot","healthcheck"})
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._robots: RobotFileParser | None=None
        self._form: Any=None
        self._total=0
        self._next=1
        self._seen: set[tuple[str,int]]=set()
        self._observed: dict[tuple[str,int],tuple[Any,...]]={}
        self._overlap_notices: set[str]=set()
        self._notices: dict[str,Any]={}

    def _request_public(self, method, url, *, data=None, ajax=False, referer=None, allow_status=()):
        global _last_request
        if self.profile.blocked_reason: raise SourceAccessError(self.profile.blocked_reason)
        # JSF form actions may contain only a fresh server-issued session suffix;
        # never persist such URLs or form tokens. All requests stay on this host.
        p=urlsplit(url)
        path=p.path.split(";")[0]
        if path not in {"/robots.txt","/akosta/lots.xhtml","/akosta/lotCard.xhtml","/akosta/auctionCard.xhtml"}: fail("unexpected request path")
        source_url(url,path)
        with _LOCK:
            if self._robots is not None and path!="/robots.txt" and not self._robots.can_fetch("BankrotAI",url):raise SourceAccessError(f"{SOURCE}: robots.txt denied public path")
            time.sleep(max(0,GAP_SECONDS-(time.monotonic()-_last_request)))
            headers={"User-Agent":"BankrotAI/1.0 (+https://github.com/Maximiliamos/torgi; public read-only connector)"}
            if referer: headers["Referer"]=referer
            if ajax:headers.update({"Faces-Request":"partial/ajax","X-Requested-With":"XMLHttpRequest"})
            try:
                response = read_with_dns_retry(
                    lambda: self.session.request(method, url, data=data, headers=headers,
                                                 timeout=self.timeout, allow_redirects=False),
                    method=method, gap=GAP_SECONDS,
                )
            finally: _last_request=time.monotonic()
            if response.status_code not in allow_status:
                self._check_response(response)
            if len(response.content)>2_000_000: fail("public document exceeds size bound")
            return response

    def _policy(self):
        if self._robots is not None:return
        url=f"https://{HOST}/robots.txt"
        r=self._request_public("get",url,allow_status=(404,))
        parser=RobotFileParser(url)
        if r.status_code==404: parser.parse(["User-agent: *","Disallow:"])
        elif r.headers.get("content-type","").lower().startswith("text/plain"):
            parser.parse(r.text.splitlines())
        else: raise SourceAccessError(f"{SOURCE}: robots.txt unverified")
        if float(parser.crawl_delay("BankrotAI") or 0)>GAP_SECONDS or parser.request_rate("BankrotAI") is not None:
            raise SourceAccessError(f"{SOURCE}: robots.txt requests stricter pacing")
        self._robots=parser

    def _get(self,url):
        self._policy()
        return BeautifulSoup(self._request_public("get",url).content,"html.parser")

    def _post(self,form,referer,data,*,ajax):
        self._policy()
        action=urljoin(referer,form.get("action",""))
        # Card form targets URL without parm but linked form ViewState is fresh.
        p=urlsplit(action)
        if p.path.split(";")[0]=="/akosta/lotCard.xhtml" and not p.query:
            action=action+"?"+urlsplit(referer).query
        response=self._request_public("post",action,data=data,ajax=ajax,referer=referer,allow_status=(302,303) if not ajax else ())
        if ajax:
            try: root=ET.fromstring(response.content)
            except ET.ParseError:fail("invalid native AJAX response")
            if root.tag!="partial-response" or root.find(".//error") is not None:fail("native AJAX error")
            return root
        return response

    def _ajax_redirect(self,root,expected):
        red=root.find(".//redirect")
        if red is None or root.find(".//update") is not None:fail("expected native redirect absent")
        return source_url(urljoin(LISTING,red.attrib.get("url","")),expected)

    def _initial(self, keyword=None):
        doc=self._get(LISTING)
        f=doc.select_one("form#formMain")
        if f is None: fail("initial catalogue form absent")
        states=[x for x in f.select("[id$='stateTable_data'] > tr") if norm(txt(x))==ACTIVE]
        if len(states)!=1 or not states[0].select_one("input[name]"): fail("native acceptance selector absent")
        # Set exactly one status; do not carry any previously selected status.
        for el in f.select("[id$='stateTable_data'] input, [id$='stateTable'] > div input"):
            el.attrs.pop("checked",None)
        checkbox=states[0].select_one("input[name]")["name"]
        button=f.select_one("button[id$='cbLotFilterFindId']")
        if button is None:fail("native filter button absent")
        btn=button["id"]; d=form_data(f,checkbox)
        if keyword is not None:
            if not _NOTICE.fullmatch(keyword) or not f.select_one('input[name="formMain:inputKeyWordId"]'):
                fail("native notice filter missing")
            d["formMain:inputKeyWordId"]=keyword
        d.update({"javax.faces.partial.ajax":"true","javax.faces.source":btn,"javax.faces.partial.execute":"@all","javax.faces.partial.render":"formMain",btn:btn})
        root=self._post(f,LISTING,d,ajax=True)
        self._form,self._total,rows=filtered_catalogue(self._get(self._ajax_redirect(root,"/akosta/lots.xhtml")))
        if keyword is not None:
            if not rows or any(row.notice!=keyword for row in rows):fail("exact notice partition did not echo expected identity")
        return rows

    def _page(self,page):
        if page!=self._next: fail("nonsequential catalogue request cannot prove coverage")
        if page==1:
            self._seen.clear(); self._observed.clear(); self._overlap_notices.clear(); self._notices.clear()
            return self._initial()
        d=form_data(self._form)
        d.update({"javax.faces.partial.ajax":"true","javax.faces.source":TABLE,"javax.faces.partial.execute":TABLE,"javax.faces.partial.render":TABLE,TABLE:TABLE,
            TABLE+"_pagination":"true",TABLE+"_first":str((page-1)*PAGE_SIZE),TABLE+"_rows":str(PAGE_SIZE),TABLE+"_skipChildren":"true",TABLE+"_encodeFeature":"true"})
        root=self._post(self._form,LISTING,d,ajax=True)
        updates={x.get("id"):x.text for x in root.iter("update")}
        if TABLE not in updates or root.find(".//redirect") is not None:fail("native page update absent")
        state=[v for k,v in updates.items() if k and "javax.faces.ViewState" in k]
        if len(state)!=1 or not state[0]:fail("fresh pagination view state absent")
        self._form.select_one('input[name="javax.faces.ViewState"]')["value"]=state[0]
        args=[x.text for x in root.iter("extension") if x.get("ln")=="primefaces" and x.get("type")=="args"]
        if len(args)!=1 or json.loads(args[0]).get("totalRecords")!=self._total:fail("catalogue total changed during traversal")
        body=BeautifulSoup(updates[TABLE],"html.parser")
        return rows_from(body.select("tr"),first=(page-1)*PAGE_SIZE,total=self._total)

    def _notice(self,doc,url):
        f=doc.select_one("form#formMain")
        links=[a for lab in doc.select(".form-item > label") if norm(txt(lab)).startswith("торги №") for a in lab.parent.select("a[onclick]")]
        if f is None or len(links)!=1:fail("native linked notice unavailable")
        m=re.fullmatch(r"mojarra\.jsfcljs\(document\.getElementById\('formMain'\),\{'(formMain:j_idt\d+)':'\1'\},''\);return false;?",links[0]["onclick"])
        if not m:fail("unrecognized public notice action")
        d=form_data(f);d[m[1]]=m[1]
        r=self._post(f,url,d,ajax=False)
        if r.status_code not in {302,303}:fail("notice redirect absent")
        notice=source_url(urljoin(url,r.headers.get("Location","")),"/akosta/auctionCard.xhtml")
        return self._get(notice)

    def _period_schedule(self,doc,url):
        table=period_table(doc)
        wrapper=table.find_parent("div",class_="ui-datatable")
        pager=wrapper.select_one(".ui-paginator-current") if wrapper else None
        match=re.fullmatch(r"\(1 of (\d+)\)",txt(pager)) if pager else None
        if not match or int(match[1])==1:
            return parse_periods(doc)
        pages=int(match[1])
        f=doc.select_one("form#formMain")
        if (not f or wrapper.get("id")!=PERIOD_TABLE or not 2<=pages<=100
                or not wrapper.select_one(".ui-paginator-page.ui-state-active")
                or txt(wrapper.select_one(".ui-paginator-page.ui-state-active"))!="1"
                or not wrapper.select_one(".ui-paginator-next:not(.ui-state-disabled)")
                or not wrapper.select_one(".ui-paginator-last:not(.ui-state-disabled)")):
            fail("unverified native price schedule pagination")
        size_element=wrapper.select_one(f'select[name="{PERIOD_TABLE}_rppDD"] option[selected]')
        if size_element is None or size_element.get("value") not in {"10","20","50"}:
            fail("unverified native price schedule page size")
        size=int(size_element["value"])
        body=table.select_one(f'tbody[id="{PERIOD_TABLE}_data"]')
        if body is None:fail("native price schedule body absent")
        seen: set[str]=set()
        rows=indexed_period_rows(body.find_all("tr",recursive=False),first=0,maximum=size,seen=seen)
        if len(rows)!=size:fail("truncated first price schedule page")
        periods=parse_period_rows(rows)
        totals: list[int]=[]
        for script in doc.select("script"):
            code=script.get_text()
            if len(code)<20000 and re.search(r'id\s*:\s*["\']formMain:dataRSList["\']',code):
                totals.extend(int(n) for n in re.findall(r'\browCount\s*:\s*(\d+)',code))
        if len(set(totals))>1:fail("contradictory native price schedule totals")
        total=totals[0] if totals else None
        for page in range(1,pages):
            d=form_data(f)
            d.update({"javax.faces.partial.ajax":"true","javax.faces.source":PERIOD_TABLE,
                "javax.faces.partial.execute":PERIOD_TABLE,"javax.faces.partial.render":PERIOD_TABLE,PERIOD_TABLE:PERIOD_TABLE,
                PERIOD_TABLE+"_pagination":"true",PERIOD_TABLE+"_first":str(page*size),PERIOD_TABLE+"_rows":str(size),
                PERIOD_TABLE+"_skipChildren":"true",PERIOD_TABLE+"_encodeFeature":"true"})
            root=self._post(f,url,d,ajax=True)
            updates={x.get("id"):x.text for x in root.iter("update")}
            states=[v for k,v in updates.items() if k and "javax.faces.ViewState" in k]
            args=[x.text for x in root.iter("extension") if x.get("ln")=="primefaces" and x.get("type")=="args"]
            if PERIOD_TABLE not in updates or len(states)!=1 or not states[0] or root.find(".//redirect") is not None or len(args)>1:
                fail("native price schedule AJAX page absent")
            if args:
                native_total=json.loads(args[0] or "{}").get("totalRecords")
                if native_total is not None:
                    if type(native_total) is not int or (total is not None and total!=native_total):
                        fail("price schedule total changed")
                    total=native_total
            if total is not None and not (pages-1)*size<total<=pages*size:
                fail("native price schedule total disagrees with paginator")
            f.select_one('input[name="javax.faces.ViewState"]')["value"]=states[0]
            raw=BeautifulSoup(updates[PERIOD_TABLE],"html.parser")
            body=raw.select_one(f'tbody[id="{PERIOD_TABLE}_data"]')
            rows=indexed_period_rows(body.find_all("tr",recursive=False) if body else raw.find_all("tr"),first=page*size,maximum=size,seen=seen)
            if page<pages-1 and len(rows)!=size:fail("truncated intermediate price schedule page")
            periods=parse_period_rows(rows,periods)
        if total is None or len(periods)!=total or len(seen)!=total:
            fail("price schedule native total not reconciled")
        return validate_period_deposit_scope(periods)

    def _detail(self,url,expected=None,external_id=None):
        doc=self._get(url)
        header=doc.select_one(".header-block-title")
        match=re.fullmatch(r"Лот №\s*(\d+)\s*\(извещение №\s*(\d+-[А-ЯЁ]{3,5})\)",txt(header)) if header else None
        if not match or (expected and expected.key!=(match[2],int(match[1]))):fail("card identity changed before notice lookup")
        periods=self._period_schedule(doc,url) if kind(field(doc,"Вид торгов",required=True))=="public_offer" else None
        notice=self._notices.get(match[2])
        if notice is None:
            notice=self._notice(doc,url)
            self._notices[match[2]]=notice
        return parse_lot(doc,notice,url,expected,external_id,verified_periods=periods)

    def _read_row(self,row):
        d=form_data(self._form)
        d.update({"javax.faces.partial.ajax":"true","javax.faces.source":row.link,"javax.faces.partial.execute":row.link,row.link:row.link})
        root=self._post(self._form,LISTING,d,ajax=True)
        return self._detail(self._ajax_redirect(root,"/akosta/lotCard.xhtml"),row)

    @staticmethod
    def _fingerprint(row):
        return (row.notice,row.number,row.title,row.kind,row.start,row.auction,row.price)

    def _accept_rows(self,rows,reader):
        result=[]
        for row in rows:
            fingerprint=self._fingerprint(row)
            if row.key in self._seen:
                if self._observed[row.key]!=fingerprint:
                    fail("catalogue observation changed across pages")
                self._overlap_notices.add(row.notice)
                continue
            result.append(reader(row))
            self._seen.add(row.key)
            self._observed[row.key]=fingerprint
        return result

    def _sort_partition(self):
        # The public table exposes a sortable native lotNumber column. For a
        # single notice the lot number is a unique order; never trust a
        # single-column notice sort across procedure boundaries.
        column=TABLE+":lotNumber"
        th=self._form.select_one(f"th[id='{column}'].ui-sortable-column")
        if th is None: fail("native lot-number sorting unavailable")
        d=form_data(self._form)
        d.update({"javax.faces.partial.ajax":"true","javax.faces.source":TABLE,"javax.faces.partial.execute":TABLE,"javax.faces.partial.render":TABLE,TABLE:TABLE,
            TABLE+"_sorting":"true",TABLE+"_sortKey":column,TABLE+"_sortDir":"1",TABLE+"_encodeFeature":"true"})
        root=self._post(self._form,LISTING,d,ajax=True)
        updates={x.get("id"):x.text for x in root.iter("update")}
        states=[v for k,v in updates.items() if k and "javax.faces.ViewState" in k]
        args=[x.text for x in root.iter("extension") if x.get("ln")=="primefaces" and x.get("type")=="args"]
        if TABLE not in updates or len(states)!=1 or not states[0] or len(args)!=1 or json.loads(args[0]).get("totalRecords")!=self._total:
            fail("native notice sort not proven")
        self._form.select_one('input[name="javax.faces.ViewState"]')["value"]=states[0]
        return rows_from(BeautifulSoup(updates[TABLE],"html.parser").select("tr"),first=0,total=self._total)

    def _partitions(self,notice):
        partition=type(self)(timeout=self.timeout)
        try:
            rows=partition._initial(keyword=notice)
            if partition._total>PAGE_SIZE:
                rows=partition._sort_partition()
            yield partition,rows,partition._total
            for page in range(2,(partition._total+PAGE_SIZE-1)//PAGE_SIZE+1):
                partition._next=page
                yield partition,partition._page(page),partition._total
        finally:
            partition.session.close()

    def _recover_missing(self,reader=None):
        # Observed native ordering can repeat a subset of a notice at a page
        # boundary. Reopen only affected notices by the exact public search
        # field and reconcile their unique identities. A repeated row is not
        # evidence of the missing row; a stable total alone is insufficient.
        recovered: list[Any]=[]
        if len(self._seen)==self._total:return recovered
        if not self._overlap_notices or len(self._overlap_notices)>50:
            fail("unexplained coverage gap in selected catalogue")
        for notice in sorted(self._overlap_notices):
            prior={key for key in self._seen if key[0]==notice}
            observed=set()
            previous_number=0
            partition_total=None
            for partition,rows,total in self._partitions(notice):
                if partition_total is not None and partition_total!=total:fail("notice partition total changed")
                partition_total=total
                for row in rows:
                    if row.notice!=notice or row.key in observed:
                        fail("notice partition returned another or duplicate lot")
                    if total>PAGE_SIZE and row.number<=previous_number:
                        fail("notice lot-number sort is not strictly increasing")
                    previous_number=row.number
                    observed.add(row.key)
                    if row.key in self._seen:
                        if self._observed[row.key]!=self._fingerprint(row):fail("notice partition conflicts with earlier observation")
                        continue
                    if len(self._seen)>=self._total:fail("notice recovery exceeds global reported total")
                    recovered.append(reader(partition,row) if reader else partition._read_row(row))
                    self._seen.add(row.key)
                    self._observed[row.key]=self._fingerprint(row)
            if partition_total is None or len(observed)!=partition_total or not prior.issubset(observed):
                fail("exact notice partition is incomplete or changed")
        if len(self._seen)!=self._total:
            fail("unique catalogue identities do not reconcile with native total after notice recovery")
        return recovered

    def _read_page(self,page):
        from bankrotai.services.ingestion_quarantine import MAX_QUARANTINED_RECORDS_PER_PAGE
        rejected: list[dict[str, Any]] = []
        reason = "akosta_exact_asset_classifier_conflict"

        def read_row(connector, row):
            try:
                return connector._read_row(row)
            except AkostaAssetConflict as exc:
                # Only this exact content contradiction is isolated. Transport,
                # identity and other schema failures still stop the traversal.
                rejected.append({"external_id": exc.external_id, "reason": reason,
                    "record_sha256": sha256(exc.external_id.encode("utf-8")).hexdigest(),
                    "recovery_failure": None})
                if len(rejected) > MAX_QUARANTINED_RECORDS_PER_PAGE:
                    fail("systemic exact asset classifier conflicts")
                return None

        rows=self._page(page)
        observed=self._accept_rows(rows,lambda row:read_row(self,row))
        terminal=page*PAGE_SIZE>=self._total
        if terminal:
            observed.extend(self._recover_missing(reader=read_row))
            if len(self._seen)!=self._total:fail("unique catalogue identities do not reconcile with native total")
        self._next=page+1
        from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
        lots=[lot for lot in observed if lot is not None]
        property_count=sum(is_sale_real_estate_lot(lot) for lot in lots)
        return ConnectorPage(lots,None if terminal else str(page+1),{"source":SOURCE,"source_scope":SCOPE,"page":page,"catalogue_lots":len(observed),"items_on_page":len(observed),"detail_attempts":len(observed),"property_hint_candidates":property_count+len(rejected),"verified_property_lots":property_count,"details_rejected":len(rejected),"quarantined_records":len(rejected),"quarantine_reasons":{reason:len(rejected)} if rejected else {},"quarantine_samples":rejected,"rejection_codes":{reason:len(rejected)} if rejected else {},"progress_current":len(self._seen),"progress_total":self._total,"catalogue_pagination":"terminal" if terminal else "more","terminal_page_proven":terminal,"complete_source_inventory":False,"safe_for_archival":False,"reconcile_missing":False})

    async def search(self,filters,cursor=None):
        f=filters if isinstance(filters,EtpSearchFilters) else EtpSearchFilters(**(filters or {}))
        if f.query or f.page_size not in (None,PAGE_SIZE):fail("unsupported catalogue filter")
        return await asyncio.to_thread(self._read_page,int(cursor or f.page))

    def _fetch(self,external_id):
        m=re.fullmatch(r"akosta\.info:(\d+-[А-ЯЁ]{3,5}):(\d+):([0-9A-Fa-f]{24,128})",external_id)
        if not m:fail("invalid exact Akosta lot ID")
        return self._detail(CARD+"?"+urlencode({"parm":m[3]}),external_id=external_id)

    async def fetch_lot(self,external_id):
        return await asyncio.to_thread(self._fetch,external_id)

    async def healthcheck(self):
        try:
            other=type(self)()
            rows=await asyncio.to_thread(other._initial)
            return ConnectorHealth("ok","Selected public catalogue verified; full pass not implied",{"source":SOURCE,"first_page":len(rows),"total":other._total})
        except Exception as exc:return ConnectorHealth("degraded",str(exc),{"source":SOURCE})
