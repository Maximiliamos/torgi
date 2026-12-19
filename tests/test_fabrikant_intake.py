import pytest

from bankrotai.connectors.etp_sources.common import SourceSchemaError
from bankrotai.connectors.etp_sources.fabrikant import CATALOGUE_URL
from bankrotai.connectors.etp_sources.fabrikant_intake import next_search, supplement_url


def rendered(total, pages, status=None):
    text = ('"keys":{"page":"page_number","limit":"page_limit"},"defaultLimit":10,'
            f'"total":{total},"pages":{pages},"section_ids":["6"]')
    if status:
        text += f',"page_limit":"40","statuses":["{status}"]'
    return text.encode()


def test_capped_catalogue_visits_both_public_intake_groups_then_resumes():
    assert next_search(rendered(261270, 100), 1, True, None) == "intake:1:1"
    assert next_search(rendered(804, 21, "1"), 1, True, "1") == "intake:1:2"
    assert next_search(rendered(804, 21, "1"), 21, False, "1") == "intake:5:1"
    assert next_search(rendered(78, 2, "5"), 2, False, "5") == "2"
    assert next_search(rendered(261270, 100), 2, True, None) == "3"
    assert next_search(rendered(261270, 100), 100, False, None) is None
    assert next_search(b"<html/>", 1, True, None) == "2"
    url, status, page = supplement_url("intake:5:2", CATALOGUE_URL)
    assert status == "5" and page == 2
    assert url.endswith("section_ids%5B%5D=6&page_limit=40&statuses%5B%5D=5&page_number=2")


@pytest.mark.parametrize("value", ["intake:4:1", "intake:5:26", "intake:1:0", "intake:1:1&x"])
def test_intake_rejects_noncanonical_cursor(value):
    with pytest.raises(SourceSchemaError):
        supplement_url(value, CATALOGUE_URL)


def test_wrong_filter_or_truncated_results_cannot_silently_complete():
    with pytest.raises(SourceSchemaError):
        next_search(rendered(78, 2, "1"), 2, False, "5")
    with pytest.raises(SourceSchemaError):
        next_search(rendered(804, 21, "1"), 20, False, "1")
