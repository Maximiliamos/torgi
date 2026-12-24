from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources.integration import SistematorgConnector
from bankrotai.connectors.etp_sources.vertrades import VertradesCardError, parse_catalogue_page
from bankrotai.services.ingestion_models import SourceSyncResult
from bankrotai.services.ingestion_quarantine import merge_page_quarantine
from bankrotai.services.sale_evidence import Walk
from test_vertrades_catalogue_contract import _div_procedure, _row


def test_sistematorg_malformed_procedure_count_reaches_ingestion_quarantine(monkeypatch):
    html = """
    <table><tbody><tr onclick="window.location='/trade_view.php?trade_nid=68253'">
    <td>20831-ОАОФ</td><td>Всего лотов: 2. Лот №1: Земельный участок. Лот №2: Автомобиль.</td><td>Организатор</td>
    </tr><tr onclick="window.location='/trade_view.php?trade_nid=68254'">
    <td>20832-ОАОФ</td><td>Всего лотов: 2. Лот №1: Квартира.</td><td>Организатор</td>
    </tr></tbody></table>
    """
    connector = SistematorgConnector()
    monkeypatch.setattr(connector.client, "fetch_catalogue_page", lambda _: SimpleNamespace(
        content=html.encode(), url="https://sistematorg.com/tradelist.php",
    ))
    page = asyncio.run(connector.search({}))
    assert [lot.external_id for lot in page.items] == ["sistematorg.com:68253:1"]
    assert page.metadata["raw_ids"] == ["sistematorg.com:68253:1", "sistematorg.com:68253:2"]
    assert page.metadata["catalogue_rejects"] == {"declared_lot_count_mismatch": 1}
    result = SourceSyncResult("sistematorg.com")
    merge_page_quarantine(result, page.metadata)
    assert result.quarantined_records == 1
    assert result.quarantine_reasons == {"sistematorg_declared_lot_count_mismatch": 1}
    evidence = Walk("sistematorg.com").page(None, page)
    assert evidence["quarantine"] == result.quarantine_reasons
    assert page.metadata["complete_source_inventory"] is False
    assert page.metadata["safe_for_archival"] is False


@pytest.mark.parametrize("fault", ["absent", "ambiguous"])
def test_vertrades_legacy_property_row_cannot_silently_disappear(fault):
    row = _row("55-АП", 1, "Жилое здание 29 кв.м.", "100000.00", 102259678, "Торги завершены")
    if fault == "absent":
        row = row.replace("/showTrades?id=102259678", "https://evil.example/showTrades?id=102259678")
    else:
        row = row.replace("Жилое здание", "<a href='/showTrades?id=999'>Жилое здание</a>")
    with pytest.raises(VertradesCardError, match="missing_or_ambiguous_legacy_property_identity"):
        parse_catalogue_page("<table>" + row + "</table>")


def test_vertrades_div_with_property_and_missing_procedure_link_is_not_skipped():
    row = _div_procedure("150-АП", 102288306, [(1, "Земельный участок", "30 000,00", "Торги завершены")])
    row = row.replace("<a href='/showTrades?id=102288306'>150-АП</a>", "150-АП")
    with pytest.raises(VertradesCardError, match="missing_div_procedure_url_for_property"):
        parse_catalogue_page(row)
