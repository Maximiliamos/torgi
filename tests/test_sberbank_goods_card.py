import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from bankrotai.connectors.registry import connector_registry
from bankrotai.connectors.etp_sources.sberbank_ast_contract import (
    SberbankAstContractError, detail_url_from_external_id, parse_detail,
)
from bankrotai.connectors.etp_sources.sberbank_ast_detail import build_goods_card_request, parse_goods_card

ID = 'sberbank-ast.ru:12-0-0-62043'


def card():
    # Reduced public ContractVersion=2 response; contacts/documents omitted.
    return {'GoodsCard':{'ContractVersion':'2','Goods':{
        'Id':'62043','Type':{'Id':'12','Name':'Земельные участки'},
        'Name':'Земельный участок, КН 47:07:0479003:523',
        'Description':'Земельный участок 800 кв. м., кадастровый номер 47:07:0479003:523',
        'Price':'99999','Source':{'TradeSection':{'Id':'13'},'Purchase':{'Id':'4295995'}},
        'Region':{'Name':'Ленинградская область','Address':'д. Скотное'},'OperationType':'Продажа'},
        'Bid':{'Id':'3470226','Number':'1','TradeSection':{'Id':'13'},
               'Status':{'Name':'Опубликован(-а)'},'Price':{'Initial':'4770000.00','Current':'4700000.00'},
               'Deposit':'954000.00','Schedule':{'AuctionStart':'2026-12-29T12:00:00'}},
        'Purchase':{'Id':'4295995','Code':'SBR013-2611180007-0','TradeSection':{'Id':'13'},
                    'Organizer':{'Address':'чужой адрес организатора'}},
        'Location':{'Address':'Ленинградская область, д. Скотное','Latitude':'60.17','Longitude':'30.37'},
        'Recommendations':[{'Goods':{'Id':'999','Name':'Квартира 77:01:0000001:999'},
                            'Bid':{'Status':{'Name':'Торги завершены'},'Price':{'Initial':'1'}}}]}}


def test_reads_exact_goods_bid_instead_of_shell_recommendations_or_advertisement_price():
    lot=parse_goods_card(card(),external_id=ID)
    assert lot.title.startswith('Земельный участок') and lot.category!='other'
    assert lot.cadastral_number=='47:07:0479003:523'
    assert lot.start_price==4770000 and lot.current_price==4700000 and lot.deposit_amount==954000
    assert lot.auction_status=='scheduled'
    assert lot.address=='Ленинградская область, д. Скотное'
    assert lot.procedure_number=='SBR013-2611180007-0'
    assert lot.auction_at.isoformat()=='2026-12-29T12:00:00+03:00'
    assert lot.auction_timezone=='Europe/Moscow'
    assert lot.raw_data['source_schedule']['AuctionStart']=='2026-12-29T12:00:00'
    assert 'Recommendations' not in lot.raw_data and 'Latitude' not in lot.raw_data


def test_only_exact_bid_schedule_supplies_auction_dates():
    payload=card()
    payload['GoodsCard']['Bid']['Schedule']={
        'RequestStart':'2026-12-01T09:00:00Z',
        'RequestStop':'2026-12-28T18:00:00',
        'Result':'2026-12-30T12:00:00',
    }
    payload['GoodsCard']['Recommendations'][0]['Bid']['Schedule']={'AuctionStart':'2027-01-01T12:00:00'}
    lot=parse_goods_card(payload,external_id=ID)
    assert lot.application_start_at.isoformat()=='2026-12-01T12:00:00+03:00'
    assert lot.application_deadline.isoformat()=='2026-12-28T18:00:00+03:00'
    assert lot.auction_at is None


@pytest.mark.parametrize('bad',['2026-12-29','2026-02-31T12:00:00',123])
def test_invalid_or_date_only_schedule_cannot_invent_an_auction_time(bad):
    payload=card();payload['GoodsCard']['Bid']['Schedule']['AuctionStart']=bad
    with pytest.raises(SberbankAstContractError,match='business datetime'):
        parse_goods_card(payload,external_id=ID)


@pytest.mark.parametrize('alter', ['id','type','scope','purchase','contract','root'])
def test_rejects_unproven_identity_or_wrong_scope(alter):
    payload=card();c=payload['GoodsCard']
    if alter=='id':c['Goods']['Id']='999'
    if alter=='type':c['Goods']['Type']['Id']='11'
    if alter=='scope':c['Bid']['TradeSection']['Id']='12'
    if alter=='purchase':c['Purchase']['Id']='999'
    if alter=='contract':c['ContractVersion']='3'
    if alter=='root':del c['Goods']
    with pytest.raises(SberbankAstContractError):parse_goods_card(payload,external_id=ID)


def test_recommendation_does_not_fill_missing_own_price_or_status():
    payload=deepcopy(card());payload['GoodsCard']['Bid']['Price']={}
    payload['GoodsCard']['Bid']['Status']={}
    lot=parse_goods_card(payload,external_id=ID)
    assert lot.start_price is None and lot.current_price is None and lot.auction_status=='unknown'


def test_vue_shell_cannot_become_contacts_property():
    shell='<h2>Контакты</h2><p>'+('Недвижимое имущество ' * 30)+'</p><a-form></a-form><script src="GoodsViewCatalog.Apl.js"></script>'
    with pytest.raises(SberbankAstContractError):parse_detail(shell,detail_url=detail_url_from_external_id(ID),external_id=ID)


def test_connector_uses_public_read_only_template_contract():
    c=connector_registry.create('sberbank-ast.ru');response=Mock();response.json.return_value=card()
    c._read_request=Mock(return_value=response)
    lot=asyncio.run(c.fetch_lot(ID))
    url,payload=build_goods_card_request(ID)
    c._read_request.assert_called_once_with('post',url,json=payload,timeout=c.timeout,allow_redirects=False)
    assert payload['actionType']=='TEMPLATE' and payload['windowCode']==payload['actionCode']
    assert lot.external_id==ID


def test_unknown_middle_components_cannot_be_silently_dropped():
    with pytest.raises(SberbankAstContractError):build_goods_card_request('sberbank-ast.ru:12-1-0-62043')


def test_explicit_lease_cannot_pass_sale_filter():
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
    payload=card();payload['GoodsCard']['Goods']['OperationType']='Аренда'
    assert not is_sale_real_estate_lot(parse_goods_card(payload,external_id=ID))


def test_optional_redundant_source_purchase_id_can_be_absent_in_v2():
    payload=card();del payload['GoodsCard']['Goods']['Source']['Purchase']['Id']
    lot=parse_goods_card(payload,external_id=ID)
    assert lot.procedure_number=='SBR013-2611180007-0'
    assert lot.raw_data['source_bid_id']=='3470226'


def test_exact_purchase_type_proves_public_offer_not_result_clock():
    from bankrotai.services.source_auction_facts import auction_timing_kind, has_public_offer_period
    payload = card()
    payload['GoodsCard']['Bid']['Process'] = {'Kind': 'Bankruptcy', 'HasReductionPeriods': '0'}
    payload['GoodsCard']['Bid']['Schedule'] = {
        'RequestStart': '2026-12-09T10:00:00', 'RequestStop': '2027-02-08T10:00:00',
        'Result': '2027-02-08T17:00:00',
    }
    payload['GoodsCard']['Purchase']['Type'] = {'Id': '8', 'Name': 'Публичное предложение'}
    connector = connector_registry.create('sberbank-ast.ru')
    response = Mock(); response.json.return_value = payload
    connector._read_request = Mock(return_value=response)
    lot = asyncio.run(connector.fetch_lot(ID))
    assert lot.auction_type == 'Публичное предложение'
    assert lot.raw_data['source_auction_process'] == 'Bankruptcy'
    assert lot.raw_data['source_purchase_type'] == {'Id': '8', 'Name': 'Публичное предложение'}
    assert lot.application_start_at.isoformat() == '2026-12-09T10:00:00+03:00'
    assert lot.application_deadline.isoformat() == '2027-02-08T10:00:00+03:00'
    assert lot.auction_at is None
    assert auction_timing_kind(lot) == 'public_offer'
    assert has_public_offer_period(lot)


@pytest.mark.parametrize('kind,purchase_type', [
    ('Bankruptcy', {'Id': '8', 'Name': 'Аукцион'}),
    ('Bankruptcy', {'Id': '7', 'Name': 'Публичное предложение'}),
    ('Bankruptcy', {}),
    ('Auction', {'Id': '8', 'Name': 'Публичное предложение'}),
])
def test_unverified_purchase_type_does_not_override_bid_process(kind, purchase_type):
    from bankrotai.services.source_auction_facts import auction_timing_kind
    payload = card()
    payload['GoodsCard']['Bid']['Process'] = {'Kind': kind}
    payload['GoodsCard']['Purchase']['Type'] = purchase_type
    lot = parse_goods_card(payload, external_id=ID)
    assert lot.auction_type == kind
    assert auction_timing_kind(lot) != 'public_offer'


def test_chrome_sber_period_uses_verified_catalogue_stage():
    from bankrotai.connectors.etp_sources.chrome_import import verified_sber
    from bankrotai.connectors.etp_sources.sberbank_ast_contract import BANKRUPTCY_SOURCE, REAL_ESTATE_BRANCH

    data = card()
    data["GoodsCard"]["Bid"]["Status"] = {"Id": "50", "Name": "Период завершен"}
    row = {
        "objectHref": detail_url_from_external_id(ID), "title": "Земельный участок",
        "ObjectSource": BANKRUPTCY_SOURCE, "SourceTradeSectionId": "13",
        "BranchGroup": REAL_ESTATE_BRANCH, "purchAmountRUB": "4770000",
        "PurchaseStageTerm": "Завершена", "purchCode": "SBR013-2611180007-0.1",
    }
    batch = {"catalog": {"1": {"Total": 1, "PurchaseList": [{"_source": row}]}},
             "keys": [ID], "cards": {ID: data}}
    issues = {}
    lot, = verified_sber(batch, issues)
    assert not issues and lot.auction_status == "closed" and lot.current_price == 4700000
    row["PurchaseStageTerm"] = "Прием заявок"
    lot, = verified_sber(batch, issues)
    assert lot.auction_status == "active"
    data["GoodsCard"]["Bid"]["Price"]["Current"] = None
    assert list(verified_sber(batch, issues)) == []
    assert ID in issues


def test_chrome_rejects_other_sources(tmp_path):
    from bankrotai.connectors.etp_sources.chrome_crawl import payload

    with pytest.raises(ValueError):
        payload(tmp_path, "tbankrot.ru", True)


def test_chrome_collect_accepts_bound_goods_response_without_price_widget(tmp_path, monkeypatch):
    from bankrotai.connectors.etp_sources import chrome_collect
    from types import SimpleNamespace
    import json

    context = Mock()
    index, page = Mock(url="https://www.sberbank-ast.ru/"), Mock(url=detail_url_from_external_id(ID))
    context.new_page.side_effect = [index, page]
    index.goto.return_value.status = 200
    index.evaluate.return_value = {"Total": 1}
    monkeypatch.setattr(chrome_collect.sber, "parse_catalogue_page", lambda *a, **k:
                        SimpleNamespace(lots=[], api_total_reported=1, next_page=None))
    monkeypatch.setattr(chrome_collect, "navigate", lambda *a: None)
    monkeypatch.setattr(chrome_collect.time, "sleep", lambda n: None)
    page.locator.return_value.inner_text.return_value = "Загрузка"
    from contextlib import nullcontext
    response = Mock(status=200)
    response.json.return_value = card()
    page.expect_response.return_value = nullcontext(SimpleNamespace(value=response))
    chrome_collect.collect_sber(context, tmp_path, [ID])
    assert json.loads((tmp_path / "12-0-0-62043.json").read_text(encoding="utf-8")) == card()
    page.close.assert_called_once()


def test_protection_page_is_an_access_error_not_a_schema_failure():
    from bankrotai.connectors.etp_sources.integration import SourceAccessError

    connector = connector_registry.create("sberbank-ast.ru")
    response = Mock(content="Действия блокированы защитой ЭТП".encode())
    response.json.side_effect = ValueError()
    connector._read_request = Mock(return_value=response)
    with pytest.raises(SourceAccessError, match="provider protection"):
        asyncio.run(connector.fetch_lot(ID))
