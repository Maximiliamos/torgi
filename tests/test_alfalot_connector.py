import asyncio
import json
from datetime import datetime, timezone

import pytest
import requests

from bankrotai.connectors.etp_sources.alfalot import (
    API_URL, AlfalotConnector, catalogue_params, normalize_detail, parse_catalogue,
)
from bankrotai.connectors.etp_sources.common import EtpSearchFilters, EtpSourceProfile, SourceSchemaError


def row(n=1, title='Квартира 50 кв.м., 76:23:010101:1, г. Ярославль, ул. Победы, д. 12'):
    return dict(identifier='0012345678DS',lotNumber=n,type='SALE',uuid=f'coretest{n:05}',title=title,
        lotLink=f'/app/LotCard/page?LotCard.lotEntity=LT%3Acoretest{n:05}',
        gdStartDate='20.11.2026 10:00',gdEndDate='20.12.2026 18:00&nbsp;МСК')


def html(n=1, *, initial='10 000,00 руб.', status='Идет прием заявок'):
    return f'''<h1>Лот 0012345678DS.lot{n}</h1><table>
    <tr><td>Номер процедуры</td><td>0012345678DS</td></tr>
    <tr><td>Номер лота</td><td>{n}</td></tr>
    <tr><td>Наименование имущества</td><td>Квартира 50 кв.м., 76:23:010101:1, г. Ярославль, ул. Победы, д. 12</td></tr>
    <tr><td>Начальная цена лота</td><td>{initial}</td></tr>
    <tr><td>Размер задатка</td><td>999 999 руб.</td></tr>
    <tr><td>Статус лота</td><td>{status}</td></tr></table>'''.encode()


class Connector(AlfalotConnector):
    profile=EtpSourceProfile(source_id='alfalot.ru',platform_name='Alfalot',platform_code='alfalot',
        listing_url='https://etp.alfalot.ru/app/SearchLots/page',lot_url_pattern='LotCard',allowed_hosts=('etp.alfalot.ru',))


class FakeSession:
    def __init__(self):
        self.headers={};self.calls=[]

    def get(self,url,**kwargs):
        self.calls.append((url,kwargs))
        response=requests.Response();response.status_code=200;response.url=url
        if url==API_URL:
            params=kwargs['params'];window=json.loads(params['limit'])
            assert json.loads(params['filter'])=={'state':['GD']}
            assert json.loads(params['query'])=={'types':['SALE','DEBTOR_SALE']}
            assert window['max']==20
            rows=([row(n,'Автомобиль VIN XTA00000000000001') for n in range(1,21)]
                  if window['min']==0 else [row(21)])
            response._content=json.dumps({'count':len(rows),'totalCount':21,'list':rows}).encode()
        else:
            response._content=html(21)
        return response


def test_selected_sale_walk_continues_after_an_entire_nonproperty_page():
    session=FakeSession();connector=Connector(session=session)
    first=asyncio.run(connector.search(EtpSearchFilters()))
    assert first.items==[] and first.next_cursor=='2'
    second=asyncio.run(connector.search(EtpSearchFilters(),first.next_cursor))
    assert second.next_cursor is None and len(second.items)==1
    lot=second.items[0]
    assert lot.external_id=='alfalot.ru:LT:coretest00021' and lot.start_price==10000
    assert lot.auction_status=='active' and lot.category=='apartment'
    assert lot.application_deadline==datetime(2026,12,20,18) and lot.auction_timezone=='Europe/Moscow'
    assert lot.raw_data['detail_identity_verified'] is True
    assert lot.raw_data['verified_source_fields']['cadastral_number']['value']=='76:23:010101:1'
    assert second.metadata['reconcile_missing'] is False and second.metadata['complete_source_inventory'] is False
    assert len(connector._seen_entities)==21 and len(session.calls)==3


@pytest.mark.parametrize('change',['duplicate','foreign','uuid','purchase','short_window'])
def test_catalogue_identity_and_complete_window_are_checked_before_any_detail(change):
    rows=[row(1),row(2)];payload={'count':2,'totalCount':2,'list':rows}
    if change=='duplicate':rows[1]=rows[0]
    elif change=='foreign':rows[0]['lotLink']='https://evil.test/app/LotCard/page?LotCard.lotEntity=LT%3Acoretest00001'
    elif change=='uuid':rows[0]['uuid']='another'
    elif change=='purchase':rows[0]['type']='BUYING'
    else:payload['totalCount']=42
    with pytest.raises(SourceSchemaError):parse_catalogue(payload,page=1)


def test_detail_cannot_borrow_another_numbered_lots_price():
    with pytest.raises(SourceSchemaError,match='lot-number'):
        normalize_detail(row(1),html(2),checked_at=datetime.now(timezone.utc))


def test_missing_initial_price_never_uses_the_deposit_or_announces_a_terminal_sale():
    lot=normalize_detail(row(),html(initial='не указана',status='Прием заявок окончен'),checked_at=datetime.now(timezone.utc))
    assert lot.start_price is None and not lot.raw_data['detail_start_price_verified']
    assert lot.auction_status=='unknown'


def test_servlet_max_is_a_fixed_count_so_last_page_is_not_repeated():
    assert json.loads(catalogue_params(3)['limit'])=={'min':40,'max':20,'updateTotalCount':True}
    assert json.loads(catalogue_params(1)['filter'])=={'state':['GD']}


def test_numbered_http_window_can_be_opened_directly_without_old_session_state():
    connector=Connector(session=FakeSession())
    result=asyncio.run(connector.search(EtpSearchFilters(page=2)))
    assert len(result.items)==1 and result.items[0].external_id=='alfalot.ru:LT:coretest00021'
    assert result.next_cursor is None



def test_saved_publication_fetches_current_labelled_dates_without_catalogue():
    from bankrotai.connectors.etp_sources.alfalot_audit import canonical_lot_url

    class DetailSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            response = requests.Response()
            response.status_code = 200
            response.url = url
            response._content = html(21).replace(
                b"</table>",
                ("<tr><td>Дата окончания подачи заявок</td><td>21.12.2026 18:30 МСК</td></tr>"
                 "<tr><td>Дата и время начала торгов</td><td>22.12.2026 10:00 МСК</td></tr></table>").encode(),
            )
            return response

    session = DetailSession()
    connector = Connector(session=session)
    entity = "LT:coretest00021"
    url = canonical_lot_url(entity)
    kwargs = dict(external_id="alfalot.ru:" + entity, lot_url=url,
                  procedure_number="0012345678DS",
                  raw_data={"native_lot_entity": entity, "lot_number": 21, "detail_identity_verified": True})
    detail = asyncio.run(connector.fetch_saved_publication(**kwargs))
    assert detail.application_deadline == datetime(2026, 12, 21, 18, 30)
    assert detail.auction_at == datetime(2026, 12, 22, 10)
    assert len(session.calls) == 1 and session.calls[0][0] == url
    with pytest.raises(SourceSchemaError, match="binding"):
        asyncio.run(connector.fetch_saved_publication(**{**kwargs, "external_id": "alfalot.ru:LT:other00000"}))
    assert len(session.calls) == 1
    with pytest.raises(SourceSchemaError, match="lot-number"):
        asyncio.run(connector.fetch_saved_publication(**{**kwargs, "procedure_number": "0012345679DS"}))


def test_current_labelled_russian_months_and_nested_auction_settings_are_parsed():
    content = html().replace(b'</table>', '''
    <tr><td>Начало подачи заявок</td><td>18 ноя 2026 15:00 МСК</td></tr>
    <tr><td>Окончание подачи заявок</td><td>16 дек 2026 15:00 МСК</td></tr>
    <tr><td>Начало проведения торгов</td><td>18 дек 2026 14:00 МСК
      <span><table><tr><td>Время ожидания ценового предложения</td><td>30 мин.</td></tr></table></span>
    </td></tr></table>'''.encode())
    lot = normalize_detail(row(), content, checked_at=datetime.now(timezone.utc))
    assert lot.application_start_at == datetime(2026, 11, 18, 15)
    assert lot.application_deadline == datetime(2026, 12, 16, 15)
    assert lot.auction_at == datetime(2026, 12, 18, 14)


def test_malformed_calendar_values_do_not_kill_alfa_lot():
    record = row()
    record["gdStartDate"] = "31.02.2026 10:00"
    record["gdEndDate"] = "20.12.2026 18:00"
    detail = html().replace(b"</table>", (
        "<tr><td>Дата окончания подачи заявок</td><td>31.02.2026 18:30 МСК</td></tr>"
        "<tr><td>Дата и время начала торгов</td><td>31.02.2026 10:00 МСК</td></tr></table>"
    ).encode())
    lot = normalize_detail(record, detail, checked_at=datetime.now(timezone.utc))
    assert lot.application_start_at is None
    assert lot.application_deadline == datetime(2026, 12, 20, 18)
    assert lot.auction_at is None


@pytest.mark.parametrize(("given","expected"), [
    ("Идет прием заявок (приостановлены)", "paused"),
    ("Прием заявок отменен", "unknown"),
    ("Торги отменены", "closed"),
    ("Торги объявлены", "scheduled"),
    ("Идет прием заявок", "active"),
])
def test_alfa_lot_distinguishes_sale_status_from_application_stage(given, expected):
    lot = normalize_detail(row(), html(status=given), checked_at=datetime.now(timezone.utc))
    assert lot.auction_status == expected


def test_multiple_cadastres_do_not_select_an_arbitrary_alfa_lot_asset():
    detail = html().replace(b"76:23:010101:1", b"76:23:010101:1, 76:23:010101:2")
    lot = normalize_detail(row(), detail, checked_at=datetime.now(timezone.utc))
    assert lot.cadastral_number is None
    assert lot.raw_data["cadastral_numbers"] == ["76:23:010101:1", "76:23:010101:2"]
    assert "cadastral_number" not in lot.raw_data["verified_source_fields"]


def test_audit_requests_one_catalogue_one_detail_and_rechecks_guard():
    class Session(FakeSession):
        def get(self, url, **kwargs):
            assert kwargs["allow_redirects"] is False
            self.calls.append(url)
            response = requests.Response()
            response.status_code, response.url = 200, url
            if url == API_URL:
                rows = [row(n) for n in range(1, 21)]
                response._content = json.dumps({"count": 20, "totalCount": 40, "list": rows}).encode()
            else:
                response._content = html(1)
            return response

    session = Session()
    checks = []
    connector = Connector(session=session)
    page = asyncio.run(connector.audit_sample(before_request=lambda: checks.append(len(session.calls))))
    assert len(page.items) == 1 and page.items[0].raw_data["detail_identity_verified"]
    assert checks == [0, 1] and len(session.calls) == 2 and page.next_cursor == "2"
    assert not page.metadata.get("source_end_verified")
    assert page.metadata["audit_request_count"] == 2
    assert page.metadata["audit_catalogue_rows"] == page.metadata["audit_candidate_count"] == 20
    assert page.metadata["audit_detail_observed"]
    session.calls.clear()
    assert not asyncio.run(connector.audit_sample(detail=False)).items
    assert session.calls == [API_URL]

    session.calls.clear()
    def stop_before_detail():
        if session.calls:
            raise RuntimeError("guard revoked")

    with pytest.raises(RuntimeError, match="guard revoked"):
        asyncio.run(connector.audit_sample(before_request=stop_before_detail))
    assert session.calls == [API_URL]
