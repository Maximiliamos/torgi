from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources.common import SourceSchemaError, SourceAccessError
from bankrotai.services.ingestion_models import SourceSyncResult
from bankrotai.services.ingestion_quarantine import (
    enforce_source_quarantine_limit, isolated_procedure_errors, quarantine_detail_error,
)
from bankrotai.services.detail_freshness import without_failed_etp_details


@pytest.mark.parametrize(("source", "message"), [
    ("etp-profit.ru", "Invalid Profit application period"),
    ("roseltorg.ru", "Unverified Roseltorg transaction or subject"),
])
def test_bad_procedure_data_never_replaces_facts_or_allows_network_errors(source, message):
    result = SourceSyncResult(source)
    lot = SimpleNamespace(external_id="sample", raw_data={"detail_enrichment_status": "failed"})
    for _ in range(6):
        assert quarantine_detail_error(result, lot, SourceSchemaError(message))
    assert isolated_procedure_errors(result, {})
    assert not without_failed_etp_details([lot], source)
    assert not quarantine_detail_error(result, lot, SourceAccessError(message))
    assert not quarantine_detail_error(result, lot, SourceSchemaError("wrong identity"))
    result.quarantine_reasons["wrong identity"] = 1
    assert not isolated_procedure_errors(result, {})
    result.quarantined_records = 21
    with pytest.raises(RuntimeError):
        enforce_source_quarantine_limit(result)


@pytest.mark.parametrize(("source", "reason"), [
    ("arbbitlot.ru", "arbbitlot_catalogue_detail_start_price_mismatch"),
    ("rus-on.ru", "etp_detail_start_price_conflicts_with_listing"),
])
def test_scattered_price_conflicts_still_have_density_and_hard_limits(source, reason):
    result = SourceSyncResult(source, items_seen=11090, quarantined_records=21,
                              quarantine_reasons={reason: 21})
    enforce_source_quarantine_limit(result)
    result.items_seen = 100
    with pytest.raises(RuntimeError):
        enforce_source_quarantine_limit(result)
    result.items_seen = 100000
    result.quarantine_reasons["missing identity"] = 1
    with pytest.raises(RuntimeError):
        enforce_source_quarantine_limit(result)
    result.quarantine_reasons = {reason: 101}
    result.quarantined_records = 101
    with pytest.raises(RuntimeError):
        enforce_source_quarantine_limit(result)


@pytest.mark.parametrize(("status", "number", "expected"), [(404, 2, True), (410, 2, True), (404, 1, False),
                                                           (403, 2, False), (429, 2, False), (500, 2, False)])
def test_removed_roseltorg_lot_only(status, number, expected):
    from requests import HTTPError, Response
    result = SourceSyncResult("roseltorg.ru")
    url = "https://www.roseltorg.ru/procedure/123/"
    lot = SimpleNamespace(external_id="roseltorg.ru:123-2", source_system="roseltorg.ru", lot_url=url + "2")
    response = Response()
    response.url = url + str(number)
    response.status_code = status
    assert quarantine_detail_error(result, lot, HTTPError(response=response)) is expected
    assert result.quarantined_records == int(expected)
