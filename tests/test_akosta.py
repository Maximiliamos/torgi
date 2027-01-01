from datetime import datetime
import asyncio
from html import escape
from types import SimpleNamespace
import pytest
import requests
from bs4 import BeautifulSoup
from bankrotai.connectors.etp_sources import akosta as a
from bankrotai.connectors.registry import connector_registry
from bankrotai.connectors.etp_sources.common import SourceSchemaError, SourceAccessError
from bankrotai.services.ingestion import default_source_specs

TOKEN="707267682048474C573E6F727758716C672038353836403B"
URL=a.CARD+"?parm="+TOKEN
NOTICE=a.CARD.replace("lotCard","auctionCard")+"?parm="+TOKEN
NUMBER="1234-ОАОФ"
PUBLIC_NUMBER="1234-ОТПП"
def soup(value):return BeautifulSoup(value,"html.parser")
def item(label,value):return f'<div class="form-item"><label>{label}:</label> {value}</div>'
def form(body,path="/akosta/lots.xhtml"):
    return f'<form id="formMain" action="{path}"><input type="hidden" name="javax.faces.ViewState" value="fresh-test-only"/><input type="hidden" name="formMain" value="formMain"/>{body}</form>'
def selection(checked=True):
    return '<table><tbody id="formMain:stateTable_data"><tr><td><input type="checkbox" name="formMain:stateTable:2:j_idt86_input" '+('checked="checked"' if checked else '')+'/>Идет приём заявок</td></tr><tr><td><input type="checkbox" name="closed"/>Торги проведены</td></tr></tbody></table><button id="formMain:cbLotFilterFindId">Найти</button>'
def listing_row(index=0,number=1,status="Идет приём заявок",notice=NUMBER):
    cells=[notice,"", "Открытый аукцион с открытой формой подачи предложений",str(number),f'<a id="{a.TABLE}:{index}:lotOpenCardLink">Земельный участок</a>',"23.12.2026 09:00:00","15.02.2027 13:00:00","Начальная: 600 000.00 Руб.",status,""]
    return f'<tr data-ri="{index}">'+''.join(f"<td>{x}</td>" for x in cells)+'</tr>'
def listing(total=1,selected=True):
    return form(selection(selected)+f'<div id="{a.TABLE}"><span class="ui-paginator-current">(Отображается 1 - {min(total,50)} из {total}, Страница: 1/{(total+49)//50})</span><table><tbody id="{a.TABLE}_data">'+''.join(listing_row(i,i+1) for i in range(min(total,50)))+'</tbody></table></div>')
def period_table():
    names=["Дата начала действия периода","Дата окончания действия периода","Стоимость","Сумма задатка","Дата окончания приема задатка"]
    rows=[["21.12.2026 13:00","26.12.2026 13:00","411 370.00 Руб.","41 137.00 Руб.","26.12.2026 13:00"],
          ["29.12.2026 13:00","27.01.2027 13:00","308 527.50 Руб.","30 852.75 Руб.","27.01.2027 13:00"]]
    return "<table><thead><tr>"+''.join(f"<th>{x}</th>" for x in names)+"</tr></thead><tbody>"+''.join("<tr>"+''.join(f"<td>{x}</td>" for x in r)+"</tr>" for r in rows)+"</tbody></table>"
def detail(public=False):
    number=PUBLIC_NUMBER if public else NUMBER
    trade="Продажа посредством публичного предложения" if public else "Открытый аукцион"
    body='<h3><div class="header-block"><div class="header-block-title">Лот № 1 (извещение №'+number+')</div><div>Идет приём заявок</div></div></h3>'
    body+=item("Вид торгов",trade)+item("Торги № "+number, '<a onclick="mojarra.jsfcljs(document.getElementById(\'formMain\'),{\'formMain:j_idt62\':\'formMain:j_idt62\'},\'\');return false">Объявление</a>')
    body+=item("Лот № 1","Земельный участок")+item("Предмет торгов (полностью)","Земельный участок площадью 600 кв. м, кадастровый номер 34:02:110003:509, адрес: тестовый адрес")+item("Классификатор товара, работ, услуг","Земельные участки")+item("Начальная стоимость","411 370.00 Руб." if public else "600 000.00 Руб.")+item("Место нахождения имущества, поставки товаров и услуг","Волгоградская обл")
    if public:body+="<table><tr><td>"+period_table()+"</td></tr></table>"
    return form(body,"/akosta/lotCard.xhtml")
def notice(public=False):
    number=PUBLIC_NUMBER if public else NUMBER
    body=f'<div class="header-block-title">Извещение №{number} от 22.12.2026</div>'+item("Вид торгов","Продажа посредством публичного предложения" if public else "Открытый аукцион")
    body+=item("Период приема заявок","21.12.2026 13:00 - 27.01.2027 13:00" if public else "23.12.2026 09:00 - 12.02.2027 20:00")
    if not public:body+=item("Дата и время начала аукциона","15.02.2027 13:00")
    return body

def test_registered_and_scheduled_nonreconciling():
    c=connector_registry.create(a.SOURCE)
    spec=next(x for x in default_source_specs() if x.source_id==a.SOURCE)
    assert c.safe_for_reconciliation is False and spec.reconcile_missing is False and spec.require_source_end is True
    assert "fetch_lot" in c.capabilities

def test_exact_auction_notice_timing_and_identity():
    row=a.filtered_catalogue(soup(listing()))[2][0]
    x=a.parse_lot(soup(detail()),soup(notice()),URL,row)
    assert x.application_start_at==datetime(2026,12,23,9)
    assert x.application_deadline==datetime(2027,2,12,20)
    assert x.auction_at==datetime(2027,2,15,13)
    assert x.category=="land" and x.cadastral_number=="34:02:110003:509" and x.start_price==600000
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(detail()),soup(notice().replace(NUMBER,"1235-ОАОФ")),URL,row)

def test_public_offer_has_exact_periods_and_no_fake_auction():
    x=a.parse_lot(soup(detail(True)),soup(notice(True)),URL)
    assert x.auction_at is None and x.auction_type=="public_offer"
    assert x.application_deadline==datetime(2027,1,27,13)
    assert len(x.public_offer_schedule)==2
    assert x.public_offer_schedule[0]["starts_at"]=="2026-12-21T13:00:00"
    assert x.public_offer_schedule[0]["ends_at"]=="2026-12-26T13:00:00"
    assert x.public_offer_schedule[0]["price"]==411370
    corrupt=detail(True).replace("29.12.2026 13:00","24.12.2026 13:00")
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(corrupt),soup(notice(True)),URL)

def test_native_filter_requires_exact_checkbox_and_row_count():
    with pytest.raises(SourceSchemaError):a.filtered_catalogue(soup(listing(selected=False)))
    with pytest.raises(SourceSchemaError):a.filtered_catalogue(soup(listing().replace("data-ri=\"0\"","data-ri=\"1\"")))
    with pytest.raises(SourceSchemaError):a.rows_from(soup(listing_row(0,status="Торги проведены")).select("tr"),first=0,total=1)
    with pytest.raises(SourceSchemaError):a.rows_from(soup(listing_row(0)+listing_row(1)).select("tr"),first=0,total=2)

class FakeSession:
    def __init__(self,responses):
        self.headers={};self.responses=iter(responses);self.calls=[]
    def request(self,method,url,**kwargs):
        self.calls.append((method,url,kwargs))
        assert not kwargs["allow_redirects"]
        status,body,headers=next(self.responses)
        r=requests.Response();r.status_code=status;r.url=url;r._content=body.encode("utf8");r.headers.update(headers)
        if "Content-Type" not in r.headers:r.headers["Content-Type"]="text/html; charset=utf-8"
        return r
def ajax_redirect(url):
    return '<?xml version="1.0"?><partial-response><redirect url="'+escape(url,quote=True)+'"/></partial-response>'

def test_selected_catalogue_to_exact_details_no_archive(monkeypatch):
    monkeypatch.setattr(a,"GAP_SECONDS",0)
    fake=FakeSession([(404,"",{}),(200,listing(selected=False),{}),(200,ajax_redirect(a.LISTING),{}),
      (200,listing(),{}),(200,ajax_redirect(URL),{}),(200,detail(),{}),(302,"",{"Location":NOTICE}),(200,notice(),{})])
    c=connector_registry.create(a.SOURCE);c.session=fake
    page=asyncio.run(c.search({}))
    assert page.next_cursor is None and page.metadata["terminal_page_proven"]
    assert page.metadata["source_scope"]==a.SCOPE and page.metadata["progress_total"]==1
    assert page.metadata["complete_source_inventory"] is False
    assert page.metadata["detail_attempts"]==1
    assert page.metadata["verified_property_lots"]==page.metadata["property_hint_candidates"]==1
    assert page.items[0].application_deadline==datetime(2027,2,12,20)
    payload=fake.calls[2][2]["data"]
    assert payload["formMain:stateTable:2:j_idt86_input"]=="on" and "closed" not in payload
    assert len(fake.calls)==8

def test_provider_refusal_no_retry(monkeypatch):
    monkeypatch.setattr(a,"GAP_SECONDS",0)
    fake=FakeSession([(404,"",{}),(429,"Too Many Requests",{})])
    c=connector_registry.create(a.SOURCE);c.session=fake
    with pytest.raises(SourceAccessError,match="429"):asyncio.run(c.search({}))
    assert len(fake.calls)==2

def test_strict_external_urls():
    for value in ["https://evil.example/akosta/lots.xhtml","https://www.akosta.info/akosta/lots.xhtml;foo=bar","http://www.akosta.info/akosta/lots.xhtml"]:
        with pytest.raises((SourceAccessError,SourceSchemaError)):a.source_url(value,"/akosta/lots.xhtml")


def test_notice_recovery_recovers_only_missing_rows(monkeypatch):
    from dataclasses import replace
    c=connector_registry.create(a.SOURCE)
    original=a.filtered_catalogue(soup(listing()))[2][0]
    second=replace(original,number=2,link="page2")
    third=replace(original,number=3,link="partition")
    c._total=3
    assert len(c._accept_rows([original,second],lambda row:row.key))==2
    assert c._accept_rows([replace(second,link="repeat")],lambda row:row.key)==[]
    monkeypatch.setattr(c,"_partitions",lambda notice:iter([(None,[original,second,third],3)]))
    assert c._recover_missing(reader=lambda part,row:row.key)==[third.key]
    assert len(c._seen)==c._total==3

def test_notice_recovery_refuses_incomplete_or_conflicting_partition(monkeypatch):
    from dataclasses import replace
    c=connector_registry.create(a.SOURCE)
    row=a.filtered_catalogue(soup(listing()))[2][0]
    c._total=3
    c._accept_rows([row],lambda r:r.key)
    c._accept_rows([replace(row,link="duplicate")],lambda r:r.key)
    monkeypatch.setattr(c,"_partitions",lambda notice:iter([(None,[row],1)]))
    with pytest.raises(SourceSchemaError,match="reconcile"):
        c._recover_missing(reader=lambda part,r:r.key)
    with pytest.raises(SourceSchemaError,match="changed"):
        c._accept_rows([replace(row,title="different")],lambda r:r.key)


def test_truncated_public_offer_schedule_cannot_claim_all_periods():
    original=period_table()
    wrapped='<div class="ui-datatable"><span class="ui-paginator-current">(Отображается 1 - 2 из 5, Страница: 1/3)</span>'+original+'</div>'
    with pytest.raises(SourceSchemaError,match="not exhausted"):
        a.parse_periods(soup(wrapped))


def test_native_single_page_schedule_template():
    wrapped='<div class="ui-datatable"><span class="ui-paginator-current">(1 of 1)</span><a class="ui-paginator-next ui-state-disabled"></a><a class="ui-paginator-last ui-state-disabled"></a><a class="ui-paginator-page ui-state-active">1</a>'+period_table()+'</div>'
    assert len(a.parse_periods(soup(wrapped)))==2


def test_native_sealed_bids_do_not_substitute_result_for_auction():
    from dataclasses import replace
    from bankrotai.services.source_auction_facts import auction_timing_kind
    label="Продажа имущества банкротов. Открытый аукцион с закрытой формой подачи предложений, закрытый по форме подачи предложений по цене."
    native="8959-ОАЗФ"
    row=replace(a.filtered_catalogue(soup(listing()))[2][0],notice=native,kind="Открытый аукцион с закрытой формой подачи предложений",auction=None)
    lot_doc=detail().replace(NUMBER,native).replace("Открытый аукцион",label)
    n=notice().replace(NUMBER,native).replace("Открытый аукцион",label.split(",")[0]).replace("Дата и время начала аукциона","Дата и время подведения итогов")
    lot=a.parse_lot(soup(lot_doc),soup(n),URL,row)
    assert lot.auction_type=="sealed_bids" and lot.auction_at is None
    assert lot.raw_data["akosta_sealed_timing_v1"]["result_at"]=="2027-02-15T13:00:00"
    assert auction_timing_kind(lot)=="sealed_bids"
    assert auction_timing_kind(replace(lot,raw_data={}))=="unknown"
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(lot_doc),soup(n),URL,replace(row,auction=datetime(2027,2,15,13)))
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(lot_doc),soup(n.replace("15.02.2027 13:00","10.02.2027 13:00")),URL,row)


def test_multi_page_public_offer_schedule_reconciles_exact_rows(monkeypatch):
    from datetime import timedelta
    monkeypatch.setattr(a,"GAP_SECONDS",0)
    t=a.PERIOD_TABLE
    initial=datetime(2026,12,21,13)
    def row(i,key=None):
        start=initial+timedelta(days=i);end=start+timedelta(hours=12)
        cols=[start.strftime("%d.%m.%Y %H:%M"),end.strftime("%d.%m.%Y %H:%M"),f"{1000-i}.00 руб.","10.00 руб.",end.strftime("%d.%m.%Y %H:%M")]
        return f'<tr data-ri="{i}" data-rk="{key if key is not None else 100+i}">'+''.join(f'<td>{x}</td>' for x in cols)+'</tr>'
    header=period_table().split("<tbody>")[0]
    wrapper=f'<div id="{t}" class="ui-datatable">'+header+f'<tbody id="{t}_data">'+''.join(row(i) for i in range(10))+'</tbody></table><span class="ui-paginator-current">(1 of 2)</span><a class="ui-paginator-page ui-state-active">1</a><a class="ui-paginator-next"></a><a class="ui-paginator-last"></a>'+f'<select name="{t}_rppDD"><option value="10" selected="selected">10</option></select></div>'
    initial_doc=form(wrapper,"/akosta/lotCard.xhtml")
    def response(data,total=11):
        return f'<partial-response><changes><update id="{t}"><![CDATA[{data}]]></update><update id="javax.faces.ViewState"><![CDATA[next-test-state]]></update><extension ln="primefaces" type="args">{{"totalRecords":{total}}}</extension></changes></partial-response>'
    def connector(payload):
        c=connector_registry.create(a.SOURCE);c.session=FakeSession([(404,"",{}),(200,payload,{})]);return c
    c=connector(response(row(10)))
    doc=soup(initial_doc); periods=c._period_schedule(doc,URL)
    assert len(periods)==11 and periods[-1]["price"]==990
    assert c.session.calls[1][2]["data"][t+"_first"]=="10"
    assert doc.select_one('input[name="javax.faces.ViewState"]')["value"]=="next-test-state"
    for payload in (response(row(10,100)),response(row(9)),response(row(10),12)):
        with pytest.raises(SourceSchemaError):connector(payload)._period_schedule(soup(initial_doc),URL)


def test_native_vehicle_classifier_overridden_only_by_exact_land_cadastre():
    from dataclasses import replace
    label="Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Автомобили"
    row=replace(a.filtered_catalogue(soup(listing()))[2][0],title="Земельный участок")
    doc=detail().replace("Земельные участки",label)
    x=a.parse_lot(soup(doc),soup(notice()),URL,row)
    assert x.category=="land" and x.raw_data["classification_correction"]
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(doc),soup(notice()),URL,replace(row,title="Автомобиль"))
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(doc.replace("34:02:110003:509","не указан")),soup(notice()),URL,row)
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(doc.replace("адрес:","автомобиль, адрес:")),soup(notice()),URL,row)


def test_global_deposit_deadline_is_not_an_earlier_interval_deadline():
    original=detail(True)
    # The first period ends 26 Dec, but the platform repeats the final offer
    # deposit cutoff 27 Jan in every row. Preserve this exact scope.
    common=original.replace("41 137.00 Руб.</td><td>26.12.2026 13:00", "41 137.00 Руб.</td><td>27.01.2027 13:00")
    lot=a.parse_lot(soup(common),soup(notice(True)),URL)
    assert lot.raw_data["offer_deposit_deadline"]=="2027-01-27T13:00:00"
    assert lot.public_offer_schedule[0]["deposit_deadline_scope"]=="offer"
    assert lot.public_offer_schedule[0]["deposit_deadline"]=="2027-01-27T13:00:00"
    if lot.current_price==411370:assert lot.deposit_deadline is None
    wrong=common.replace("30 852.75 Руб.</td><td>27.01.2027 13:00","30 852.75 Руб.</td><td>26.01.2027 13:00")
    with pytest.raises(SourceSchemaError):a.parse_lot(soup(wrong),soup(notice(True)),URL)



def test_exact_asset_conflict_quarantined_but_network_and_identity_errors_stop(monkeypatch):
    rows=a.filtered_catalogue(soup(listing(total=2)))[2]
    accepted=a.parse_lot(soup(detail()),soup(notice()),URL,rows[0])
    def make_reader(error):
        c=connector_registry.create(a.SOURCE)
        c._total=2
        monkeypatch.setattr(c,"_page",lambda page:rows)
        def read(row):
            if row.number==2:
                raise error
            return accepted
        monkeypatch.setattr(c,"_read_row",read)
        return c
    conflict_id=f"{a.SOURCE}:{rows[1].notice}:2:{TOKEN}"
    c=make_reader(a.AkostaAssetConflict(conflict_id))
    page=c._read_page(1)
    assert len(page.items)==1 and page.metadata["progress_current"]==2
    assert page.metadata["detail_attempts"]==2 and page.metadata["quarantined_records"]==1
    assert page.metadata["quarantine_samples"][0]["external_id"]==conflict_id
    assert page.metadata["safe_for_archival"] is False
    for error in (requests.ConnectionError("offline"), SourceSchemaError("identity mismatch")):
        with pytest.raises(type(error)):
            make_reader(error)._read_page(1)


def test_exact_8944_fractional_land_conflict_is_resolved_but_share_remains_excluded():
    from dataclasses import replace
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
    from bankrotai.services.source_eligibility_evidence import exclusion_reason

    native = "8944-ОТПП"
    token = "707267682048474C573E6F727758716C672038353834373B"
    url = a.CARD + "?parm=" + token
    external_id = f"akosta.info:{native}:1:{token}"
    title = "3/4 доли на земельный участок Московская область, Рузский район, д. Брыньково"
    description = ("Земельный участок, площадь 948 кв.м. (9,48 сотки), назначение: земли населенных пунктов, "
                   "кадастровый (условный) номер: 50:19:0040202:587 Находится в долевой собственности, размер доли: 3/4")
    label = "Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Автомобили"
    row = replace(a.filtered_catalogue(soup(listing()))[2][0], notice=native, title=title,
                  kind="Продажа посредством публичного предложения", start=None, auction=None)
    base = detail(True).replace(PUBLIC_NUMBER, native)
    base = base.replace(item("Лот № 1", "Земельный участок"), item("Лот № 1", title))
    base = base.replace(item("Предмет торгов (полностью)",
                            "Земельный участок площадью 600 кв. м, кадастровый номер 34:02:110003:509, адрес: тестовый адрес"),
                        item("Предмет торгов (полностью)", description))
    base = base.replace("Земельные участки", label)
    notice_doc = soup(notice(True).replace(PUBLIC_NUMBER, native))
    lot = a.parse_lot(soup(base), notice_doc, url, row, external_id=external_id)
    assert lot.external_id == external_id
    assert lot.category == "land"
    assert lot.cadastral_number == "50:19:0040202:587"
    assert lot.raw_data["classification_correction"]
    assert not is_sale_real_estate_lot(lot)
    assert exclusion_reason(lot) == "share_or_heritage"

    for bad_title, bad_description, bad_listing in (
        ("3/4 доли на автомобиль", description, title),
        ("3/4 доли на оборудование", description, title),
        (title, description.replace("размер доли: 3/4", "размер доли: 1/4"), title),
        (title, description, title.replace("3/4", "1/4")),
        (title, description + "; гараж", title),
        (title, description + "; земельный участок 50:19:0040202:588", title),
        (title, description.replace("50:19:0040202:587", "номер не указан"), title),
    ):
        assert not a.exact_land_overrides_vehicle_classifier(label, bad_title, bad_description, bad_listing)

    with pytest.raises(SourceSchemaError, match="identity mismatch"):
        a.parse_lot(soup(base), notice_doc, url, row, external_id=external_id.replace(":1:", ":2:"))


@pytest.mark.parametrize(("number", "token", "title"), [
    (10, "707267682048474C573E6F727758716C67203835355F3A3B", "Деревянный приставной столик"),
    (40, "707267682048474C573E6F727758716C672038353638343B",
     "Компактная прикроватная тумба из светлого дерева с тремя выдвижными ящиками"),
    (80, "707267682048474C573E6F727758716C67203835363A343B",
     "Классический кожаный диван в стиле Честерфилд с характерной каретной стяжкой (капитоне) и закругленными подлокотниками"),
    (101, "ABCDEF0102030405060708090A0B0C0D", "Настольная лампа"),
    (102, "ABCDEF0102030405060708090A0B0C0E", "Двухкамерный холодильник из нержавеющей стали с вертикальными ручками-толкателями"),
    (103, "ABCDEF0102030405060708090A0B0C0F", "Консоль Example от бренда Sample Model"),
])
def test_exact_8925_furniture_review_can_be_excluded_without_archival(number, token, title):
    from dataclasses import replace
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import PROOF
    from bankrotai.services.source_eligibility_evidence import exclusion_reason
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

    native = "8925-ОАОФ"
    url = a.CARD + "?parm=" + token
    external_id = f"akosta.info:{native}:{number}:{token}"
    row = replace(a.filtered_catalogue(soup(listing()))[2][0], notice=native, number=number, title=title)
    base = detail().replace(NUMBER, native)
    base = base.replace(item("Лот № 1", "Земельный участок"), item(f"Лот № {number}", title))
    base = base.replace("Лот № 1 (извещение", f"Лот № {number} (извещение")
    base = base.replace(item("Предмет торгов (полностью)",
                             "Земельный участок площадью 600 кв. м, кадастровый номер 34:02:110003:509, адрес: тестовый адрес"),
                        item("Предмет торгов (полностью)", title))
    base = base.replace("Земельные участки", "Банкротство / Прочее")
    notice_doc = soup(notice().replace(NUMBER, native))
    lot = a.parse_lot(soup(base), notice_doc, url, row, external_id=external_id)
    assert lot.external_id == external_id and lot.raw_data[PROOF]["external_id"] == external_id
    assert lot.category == "other" and not is_sale_real_estate_lot(lot)
    assert exclusion_reason(lot) == "explicit_akosta_exact_movable"
    from bankrotai.connectors.base import ConnectorPage
    from bankrotai.services.sale_evidence import Walk, record_page
    page = ConnectorPage([lot], None, {"terminal_page_proven": True})
    result = SimpleNamespace(page_evidence=Walk("akosta.info").page(None, page),
        filter_signature=None, connector_checkpoint=None, resume_cursor=None,
        review_pending=0, pages_scanned=1, source_system="akosta.info")
    added = []
    record_page(SimpleNamespace(add=added.append), "test-run", result, [], set(), [lot], set())
    assert result.review_pending == 0
    assert added[0].evidence["counts"] == {"explicit_akosta_exact_movable": 1}
    conflict = a.parse_lot(soup(base), notice_doc, url, replace(row,title="Дом с мебелью"), external_id=external_id)
    assert PROOF not in conflict.raw_data and exclusion_reason(conflict) != "explicit_akosta_exact_movable"
    for patch in (
        {"title": "Дом с мебелью"}, {"title": "Мебельный комплекс"}, {"title": "Имущественный комплекс"},
        {"description": title + "; жилой дом"}, {"description": title + " или другое имущество"},
        {"cadastral_number": "50:19:0040202:587"}, {"address": "г. Москва, ул. Ленина, д. 1"},
        {"external_id": external_id.replace(f":{number}:", ":99:")},
        {"lot_url": URL}, {"detail_level": "search"},
        {"raw_data": {**lot.raw_data, "classifier": "Земельные участки"}},
        {"raw_data": {k: v for k, v in lot.raw_data.items() if k != PROOF}},
    ):
        assert exclusion_reason(replace(lot, **patch)) != "explicit_akosta_exact_movable"
    with pytest.raises(SourceSchemaError, match="identity mismatch"):
        a.parse_lot(soup(base), notice_doc, url, row, external_id=external_id.replace(f":{number}:", ":99:"))


@pytest.mark.parametrize("title", [
    "Массивный прямоугольный обеденный стол из натурального дерева с толстыми квадратными ножками",
    "Большой распашной шкаф из дерева с темной текстурой и лаконичными круглыми ручками",
    "Прикроватная тумба",
    "Деревянный консольный столик в традиционном китайском стиле",
    "Классический деревянный комод из массива дерева",
])
def test_akosta_bounded_grammar_requires_exact_native_detail(title):
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    kwargs = dict(external_id=f"akosta.info:8925-ОАОФ:1:{TOKEN}", url=URL,
                  title=title, description=title, classifier="Банкротство / Прочее",
                  cadastral_number=None, address=None, category="other")
    assert movable_receipt(**kwargs) is not None
    assert movable_receipt(**{**kwargs, "description": title + "; участок"}) is None


@pytest.mark.parametrize("title", [
    "Дом с мебелью", "Мебельный комплекс", "Имущественный комплекс",
    "Диван и дом", "Диван с земельным участком", "Диван с мягкими подлокотниками и гаражом",
    "Диван с мягким изголовьем; другое имущество", "Столик около дома",
    "Диван с правом аренды", "Прикроватная тумба по адресу г. Москва",
    "Диван 50:19:0040202:587", "Классический диван с",
    "Темно-серая тумба или низкий столик", "Мебельный шкаф встроенный",
    "Комплект кресел", "Диван, кресло", "Диван с мягким каркасом и 2 квартиры",
])
def test_akosta_bounded_grammar_fails_closed_for_ambiguous_or_mixed_assets(title):
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    assert movable_receipt(external_id=f"akosta.info:8925-ОАОФ:1:{TOKEN}", url=URL,
        title=title, description=title, classifier="Банкротство / Прочее",
        cadastral_number=None, address=None, category="other") is None


@pytest.mark.parametrize("title", [
    "Классическое полукресло в стиле Людовика XVI (2 штуки)",
    "Прикроватная тумба Example от фабрики Sample",
    "Прикроватная тумбочка Example от итальянского бренда Sample",
    "Зеркальный телескоп, который похож на модель Example Sample",
    "Большой металлический гонг на специальной подставке",
    "Деревянный журнальный столик тёмно-коричневого цвета с нижней полкой для хранения",
    "Прикроватная тумба в современном стиле с выдвижным ящиком и нижней полкой",
    "Двухкамерный холодильник из нержавеющей стали с вертикальными ручками-толкателями",
    "Премиальная стойка для Hi-Fi",
    "Приставной столик в стиле китайского Чиппендейла или шинуазри",
    "Обеденный стул Example Sample и современный обеденный стул Sample",
    "Настольная лампа в стиле рустик",
    "Керамическая настольная лампа",
    "Традиционный буфет-витрина в георгианском стиле из коллекции Example от американского бренда Sample Furniture",
    "Тёмно-коричневая деревянная консоль или приставной столик с выдвижными ящиками и открытыми полками",
    "Классическое кресло выделяется элегантной утяжкой пуговицами на высокой спинке",
    "Изголовье кровати",
    "Бежевый пуфик из мягкой кожи на низких резных ножках",
    "Деревянная односпальная кровать с матрасом в ромбовидную стежку и прикроватной тумбой",
    "Вертикальная морозильная камера Example (высота 171 см., ширина 59,5 см.)",
    "Декоративная этническая скульптура Example (испанский бренд Sample) высотой 210 см., шириной 50 см., глубиной 30, см.",
    "Традиционное китайское кресло (2 штуки) со столиком, изготовленные из твердых пород дерева",
    "Диван ИКЕА ЭКТРОП со съёмным чехлом",
    "Кресло ИКЕА ЭКТРОП",
    "Темно-коричневый комод",
    "Темно-коричневый стол",
    "Стул IKEA EXAMPLE (2 штуки)",
    "Настольная лампа",
    "Письменный стол Example от фабрики Sample Model, выполненный в современном стиле с элементами ар-деко",
    "High-End аппаратура, которая внешне и по конструктивным особенностям напоминает модель Example AB-01",
    "Темно-серая тумба или низкий столик с двумя открытыми полками в стиле мебели IKEA",
    "Напольная акустическая система, которая внешне похожа на модель Example Sample Model французского производителя",
    "Классический напольный торшер с темной точеной деревянной стойкой и светлым коническим абажуром",
    "Точеный подсвечник классической формы",
    "Консоль Example от бренда Sample Model",
    "Классическое винтажное кресло в стиле Людовика XV с мягкой обивкой и резными деревянными ножками (2 штуки)",
    "Традиционная двухъящичная тумба (прикроватный столик) из коллекции Example Sample от американского бренда Sample Model",
    "Классическое кресло в стиле Людовика XV с резным белым деревянным каркасом и коричневой шелковистой обивкой",
    "Классический деревянный комод из массива дерева с множеством выдвижных ящиков и резными ручками",
    "Настольная лампа с квадратным деревянным основанием и белым тканевым абажуром",
    "Стул, дизайн которого внешне напоминает модель Example 1 от итальянского производителя Sample 1920",
    "Двухдверный шкаф-купе с белыми или кремовыми фасадами в лаконичной темной рамке (профиле).",
    "Большой деревянный шкаф-купе с раздвижными дверями и текстурой под натуральное дерево (орех или гикори)",
    "Декоративный фонарь или подвесной светильник из бамбука, созданный на основе винтажной рыболовной ловушки (3 штуки)",
    "Классическое кресло с высокой спинкой и мягкой подушкой в красно-терракотовой гамме",
    "Профессиональный саммит-тренажер (климбер-эллипсоид) модели Example Sample 99Ab Example Trainer",
    "Беговая дорожка модели Example Sample T3 с фирменной системой амортизации бегового полотна Example",
    "Односпальная кровать с мягким коричневым изголовьем и ярким узорчатым покрывалом",
    "Деревянный открытый стеллаж, похожий на популярные модели мебели для хранения от IKEA",
    "Деревянный стеллаж-этажерка из натурального дерева с реечными полками, похожий на универсальные модели для хранения",
    "Пуф-глайдер с маятниковым механизмом качения (например, модель Example Sample или аналогичный пуф фабрики Model)",
    "Классическое кресло в традиционную красно-синюю шотландскую клетку (tartan) с мягкими округлыми подлокотниками",
    "Боевой щит народа даяков с острова Борнео (Индонезия/Малайзия), известный как клиау (kliau) или терабаи",
    "Журнальный столик с насыщенным красно-коричневым оттенком дерева",
])
def test_new_bounded_movable_object_phrase(title):
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    kwargs = dict(external_id=f"akosta.info:1234-ОАОФ:1:{TOKEN}", url=URL,
                  title=title, description=title, classifier="Банкротство / Прочее",
                  cadastral_number=None, address=None, category="other")
    assert movable_receipt(**kwargs)
    for suffix in (" и земельный участок", " в жилом доме", "; здание"):
        assert not movable_receipt(**{**kwargs, "title": title + suffix, "description": title + suffix})
        assert not movable_receipt(**{**kwargs, "description": title + suffix})
    assert not movable_receipt(**{**kwargs, "cadastral_number": "76:01:000001:1"})
    assert not movable_receipt(**{**kwargs, "address": "г. Пример, д. 1"})
    assert not movable_receipt(**{**kwargs, "category": "real_estate"})


def test_akosta_ambiguous_art_still_requires_review():
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    title = "Традиционная настенная роспись"
    assert not movable_receipt(external_id=f"akosta.info:1234-ОАОФ:1:{TOKEN}", url=URL,
        title=title, description=title, classifier="Банкротство / Прочее",
        cadastral_number=None, address=None, category="other")


@pytest.mark.parametrize("description", [
    "Двуспальная кровать с высоким мягким изголовьем оформлена вертикальными декоративными строчками и оснащена ортопедическим основанием с ламелями",
    "Письменный стол с деревянной отделкой, двумя боковыми ящиками слева и тумбой с двумя выдвижными ящиками справа под столешницей",
    "Книжный стеллаж серии Example Design, созданный архитектором Иван Иванов (Ivan Ivanov) и Петр Петров (Petr Petrov) для итальянской фабрики Example 1920",
    "Двухъящичная тумба или прикроватный столик из коллекции Example Sample от Brand Model из массива вишни в традиционном стиле с изящными резными ножками и классической фурнитурой",
    "Керамическая настольная лампа в стиле ретро с цветами и птицами с бежевым плиссированным абажуром на резной деревянной подставке",
    "Прикроватная тумба, которая похожа на изделия итальянских брендов современного класса, таких как тумбы фабрики Example Sample",
    "Деревянная двуспальная кровать с ортопедическим основанием на ламелях и мягким светлым изголовьем с вертикальной прострочкой",
    "Белый шкаф-пенал с комбинированными секциями: закрытым верхним отделением, открытыми полками посередине и двумя выдвижными ящиками с металлическими ручками снизу.",
    "Традиционное китайское низкое кресло с подлокотниками (в стиле династий Мин или Цин), выполненное из бамбука или твердых пород дерева с лаковым покрытием сиденья (2 штуки)",
    "Традиционная индонезийская теневая кукла ваянг кулит (wayang kulit), изготовленная из расписанной и перфорированной кожи (обычно буйволиной)",
    "Традиционное балийское черно-белое полотно (вероятно, тушь или акрил на ткани/холсте), выполненное в стиле балийской народной живописи (например, школы Батуан, традиций Убуда или творчества балийских мастеров вроде Example Author / Another Artist), изображающее многофигурную мифологическую или религиозную сцену с божествами, духами и животными в плотных зарослях и орнаментах",
    "Классическая обеденная группа из деревянного стола со светлой скатертью и стульев с резными каркасами и спинками из ротанга (палхи / кане)",
])
def test_native_120_character_title_requires_complete_safe_description(description):
    from types import SimpleNamespace
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import PROOF, movable_receipt, verified_movable_exclusion
    title = description[:120].strip()
    kwargs = dict(external_id=f"akosta.info:1234-ОАОФ:1:{TOKEN}", url=URL,
                  title=title, description=description, classifier="Банкротство / Прочее",
                  cadastral_number=None, address=None, category="other")
    proof = movable_receipt(**kwargs)
    assert proof and proof["version"] == 2 and proof["description_sha256"]
    lot = SimpleNamespace(external_id=kwargs["external_id"], source_system="akosta.info",
                          detail_level="detail", lot_url=URL, title=title, description=description,
                          cadastral_number=None, address=None, category="other")
    raw = {PROOF: proof, "classifier": kwargs["classifier"]}
    assert verified_movable_exclusion(lot, raw)
    for suffix in (" и земельный участок", "; помещение", " и иной предмет", " неизвестный хвост"):
        assert not movable_receipt(**{**kwargs, "description": description + suffix})
    assert not movable_receipt(**{**kwargs, "title": title[:-1]})
    lot.description = description[:-1]
    assert not verified_movable_exclusion(lot, raw)
    lot.description = description
    assert not movable_receipt(**{**kwargs, "address": "г. Пример, дом 1"})
    assert not movable_receipt(**{**kwargs, "cadastral_number": "76:01:000001:1"})
    lot.description += " и помещение"
    assert not verified_movable_exclusion(lot, raw)


def test_native_specialized_machine_needs_exact_classifier_and_asset():
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    title = "Фронтальный погрузчик Example A903"
    classifier = "Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Специализированная техника"
    kwargs = dict(external_id=f"akosta.info:1234-ОАОФ:1:{TOKEN}", url=URL, title=title, description=title,
                  classifier=classifier, cadastral_number=None, address=None, category="vehicle")
    assert movable_receipt(**kwargs)
    assert not movable_receipt(**{**kwargs, "classifier": "Банкротство / Прочее"})
    assert not movable_receipt(**{**kwargs, "title": "Техника", "description": "Техника"})
    assert not movable_receipt(**{**kwargs, "description": title + " и склад"})
    assert not movable_receipt(**{**kwargs, "cadastral_number": "76:01:000001:1"})


@pytest.mark.parametrize("description,classifier,category", [
    ("Двуспальная кровать с высоким мягким изголовьем оформлена вертикальными декоративными строчками и оснащена ортопедическим основанием с ламелями",
     "Банкротство / Прочее", "other"),
    ("Современный напольный торшер с металлической стойкой под латунь и бежевым тканевым абажуром цилиндрической формы. ручная резная деревянная декоративная скульптура в классическом стиле",
     "Банкротство / Прочее", "other"),
    ("Обеденный стол с деревянной столешницей из дубовых реек и массивным черным основанием из керамики, который похож на модель Example 11 от итальянского бренда Sample Model, 4 стула",
     "Банкротство / Прочее", "other"),
    ("Фронтальный погрузчик Example A903",
     "Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Специализированная техника", "vehicle"),
])
def test_new_native_movable_proof_through_parser_entrypoint(description, classifier, category):
    from dataclasses import replace
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import PROOF
    from bankrotai.services.source_eligibility_evidence import exclusion_reason
    title = description[:120].strip()
    row = replace(a.filtered_catalogue(soup(listing()))[2][0], title=title)
    base = detail().replace(item("Лот № 1", "Земельный участок"), item("Лот № 1", title))
    base = base.replace(item("Предмет торгов (полностью)",
                             "Земельный участок площадью 600 кв. м, кадастровый номер 34:02:110003:509, адрес: тестовый адрес"),
                        item("Предмет торгов (полностью)", description))
    base = base.replace("Земельные участки", classifier)
    lot = a.parse_lot(soup(base), soup(notice()), URL, row, external_id=f"akosta.info:{NUMBER}:1:{TOKEN}")
    assert lot.category == category and lot.raw_data[PROOF]["version"] == 2
    assert exclusion_reason(lot) == "explicit_akosta_exact_movable"


@pytest.mark.parametrize("title,description,classifier,category", [
    ("Isuzu Fargo 1995 год", "Isuzu Fargo 1995 год",
     "Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Средства транспортные прочие, не включенные в другие группировки", "vehicle"),
    ("Mitsubishi Fuso 2001 года", "Mitsubishi Fuso 2001 года",
     "Банкротство / Материальные активы / СРЕДСТВА ТРАНСПОРТНЫЕ / Средства транспортные прочие, не включенные в другие группировки", "vehicle"),
    ("Товарно-материальные ценности",
     "Товарно-материальные ценности, запчасти и комплектующие, в том числе автотовары, электро- аудио- и видеотовары, товары для дома",
     "Банкротство / Прочее", "other"),
    ("Вещи мужские, женские, аксессуары, отпариватель (2 шт), ионизатор, принтер НР, ноутбук",
     "Вещи мужские, женские, аксессуары (100 кг), отпариватель (2 шт), ионизатор, принтер НР (в нерабочем состоянии), ноутбук (в нерабочем состоянии, нет блока питания)",
     "Банкротство / Материальные активы / товары народного потребления / Одежда, спецодежда", "other"),
])
def test_native_category_and_closed_movable_composition_reject_mixed_assets(title, description, classifier, category):
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import movable_receipt
    kwargs = dict(external_id=f"akosta.info:1234-ОАОФ:1:{TOKEN}", url=URL,
                  title=title, description=description, classifier=classifier,
                  cadastral_number=None, address=None, category=category)
    proof = movable_receipt(**kwargs)
    assert proof and proof["version"] == 2 and proof["description_sha256"]
    for suffix in (" и помещение", " и земельный участок", " и неизвестное имущество"):
        assert not movable_receipt(**{**kwargs, "description": description + suffix})
    assert not movable_receipt(**{**kwargs, "title": "Имущество"})
    assert not movable_receipt(**{**kwargs, "classifier": "unknown"})
    assert not movable_receipt(**{**kwargs, "address": "г. Пример, дом 1"})
    assert not movable_receipt(**{**kwargs, "cadastral_number": "76:01:000001:1"})


@pytest.mark.parametrize("first,second,separator", [
    ("Современный напольный торшер с деревянной стойкой из дерева и бежевым тканевым абажуром цилиндрической формы",
     "Ручная резная деревянная декоративная скульптура в классическом стиле", ". "),
    ("Винтажный напольный торшер с металлической стойкой под латунь и белым плиссированным абажуром прямоугольной формы",
     "ручная резная деревянная этническая скульптура в племенном стиле (например, Asian Carved Wood Figurine или статуэтки вроде Hampatong)", ". "),
    ("Обеденный стол с деревянной столешницей из дубовых реек и массивным черным основанием из дерева, который похож на модель Example 12 от итальянского бренда Sample Model",
     "4 стула", ", "),
    ("Обеденный стол с деревянной столешницей из буковых реек и массивным серым основанием из керамики, который похож на модель Other 20 от итальянского бренда Sample",
     "8 стульев", ", "),
])
def test_complete_native_movable_composition_checks_both_objects_and_identity(first, second, separator):
    from types import SimpleNamespace
    from bankrotai.connectors.etp_sources.akosta_asset_evidence import (
        PROOF, movable_receipt, verified_movable_exclusion,
    )
    description = first + separator + second
    title = description[:120].strip()
    kwargs = dict(external_id=f"akosta.info:{NUMBER}:1:{TOKEN}", url=URL, title=title,
                  description=description, classifier="Банкротство / Прочее",
                  cadastral_number=None, address=None, category="other")
    proof = movable_receipt(**kwargs)
    assert proof and proof["version"] == 2 and proof["description_sha256"]

    # An exact 120-char title alone cannot hide a second property or unknown object.
    for alternate in ("земельный участок", "неизвестное имущество", "здание", "иные предметы"):
        conflicting = first + separator + alternate
        assert not movable_receipt(**{**kwargs, "description": conflicting, "title": conflicting[:120].strip()})
    for extra in (" и квартира", "; имущество", ", дополнительные предметы", ". третья вещь"):
        assert not movable_receipt(**{**kwargs, "description": description + extra})
    assert not movable_receipt(**{**kwargs, "title": title[:-1]})
    assert not movable_receipt(**{**kwargs, "address": "г. Пример, дом 1"})
    assert not movable_receipt(**{**kwargs, "cadastral_number": "76:01:000001:1"})
    assert not movable_receipt(**{**kwargs, "category": "real_estate"})
    assert not movable_receipt(**{**kwargs, "external_id": kwargs["external_id"] + "00"})

    lot = SimpleNamespace(external_id=kwargs["external_id"], source_system="akosta.info",
                          detail_level="detail", lot_url=URL, title=title, description=description,
                          cadastral_number=None, address=None, category="other")
    raw = {PROOF: proof, "classifier": kwargs["classifier"]}
    assert verified_movable_exclusion(lot, raw)
    assert not verified_movable_exclusion(lot, {**raw, PROOF: {**proof, "sha256": "0" * 64}})
    assert not verified_movable_exclusion(lot, {**raw, PROOF: {**proof, "description_sha256": "0" * 64}})
    lot.source_system = "utender.ru"
    assert not verified_movable_exclusion(lot, raw)
    lot.source_system = "akosta.info"
    lot.detail_level = "preview"
    assert not verified_movable_exclusion(lot, raw)
    lot.detail_level = "detail"
    lot.external_id = f"akosta.info:{NUMBER}:2:{TOKEN}"
    assert not verified_movable_exclusion(lot, raw)
