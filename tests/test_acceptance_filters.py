from unittest.mock import Mock

import pytest
import requests

from bankrotai.connectors.etp_sources.acceptance import configure, LABEL
from bankrotai.connectors.etp_sources.common import SourceSchemaError
from bankrotai.connectors.registry import connector_registry


def reply(html):
    response = requests.Response()
    response.status_code = 200
    response._content = html.encode("utf8")
    return response


@pytest.mark.parametrize("source", ["rus-on.ru", "sistematorg.com"])
def test_acceptance_get_on_every_page(source):
    c = connector_registry.create(source)
    configure(c, source)
    session = getattr(c, "client", c).session
    session.get = Mock(return_value=reply(f'<select name="trade_state"><option selected>{LABEL}</option></select>'))
    for page in [1, 2]:
        c._request(page)
        assert session.get.call_args.kwargs["params"] == {"trade_state": LABEL, "pagenum": page}
    session.get.return_value = reply('<select name="trade_state"><option selected>Все</option></select>')
    with pytest.raises(SourceSchemaError, match="acceptance filter"):
        c._request(3)


@pytest.mark.parametrize("source", ["centerr.ru", "arbbitlot.ru", "utpl.ru", "zakazrf.ru"])
def test_search_submission_before_parsing(source):
    from bankrotai.connectors.etp_sources.etpu import SEARCH_BUTTON_FIELD, STATUS_FILTER_FIELD
    c = connector_registry.create(source)
    configure(c, source)
    client = getattr(c, "client", c)
    html = (f'<form method="post"><input name="{SEARCH_BUTTON_FIELD}" type="submit" value="Искать торги">'
            f'<select name="{STATUS_FILTER_FIELD}"><option value="7">{LABEL}</option></select></form>')
    client.session.get = Mock(return_value=reply(html))
    client.session.post = Mock(return_value=reply(html.replace("option value", "option selected value")))
    if source == "zakazrf.ru":
        client.request_page(1)
    else:
        c._request(1)
    data = client.session.post.call_args.kwargs["data"]
    assert data[STATUS_FILTER_FIELD] == "7"
    assert SEARCH_BUTTON_FIELD in data
