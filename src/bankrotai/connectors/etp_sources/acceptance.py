"""Request application-acceptance catalogues before extracting any lots."""
from bankrotai.connectors.transient_http import request_with_retries

SOURCES = {"rus-on.ru", "sistematorg.com", "ausib.ru", "etpu.ru",
           "centerr.ru", "arbbitlot.ru", "utpl.ru", "zakazrf.ru", "utender.ru"}
LABEL = "Прием заявок"


def configure(connector, source):
    if source not in SOURCES:
        return
    if source == "etpu.ru" and hasattr(connector, "client"):
        from bankrotai.connectors.etp_sources.etpu import EtpuStatusFilter
        connector.client.status_filter = EtpuStatusFilter("7", LABEL)
    elif source in {"sistematorg.com", "zakazrf.ru", "utender.ru"} and hasattr(connector, "client"):
        connector.client.acceptance_only = True
    else:
        connector.acceptance_only = True


def verify_selected(response, name, value, label=None):
    from bankrotai.connectors.etp_sources.common import SourceSchemaError, _parse_soup
    form = _parse_soup(response.content)
    selected = form.select(f'select[name="{name}"] option[selected]')
    if (len(selected) != 1 or selected[0].get("value", selected[0].get_text(strip=True)) != value
            or label and selected[0].get_text(" ", strip=True).casefold().replace("ё", "е") != label.casefold()):
        raise SourceSchemaError(f"Catalogue did not retain acceptance filter {name}")


def filtered_get(client, url, page):
    response = request_with_retries(client.session, "get", url,
        params={"trade_state": LABEL, "pagenum": page},
        timeout=client.timeout, allow_redirects=False)
    client._check_response(response)
    verify_selected(response, "trade_state", LABEL)
    client._last_response, client._last_page = response, page
    return response


def asp_catalogue(client, method, url, kwargs):
    from bankrotai.connectors.etp_sources.common import SourceSchemaError, _parse_soup
    from bankrotai.connectors.etp_sources.etpu import SEARCH_BUTTON_FIELD, _successful_search_form_data
    if method.lower() == "get":
        initial = client._plain_read(method, url, **kwargs)
        root = _parse_soup(initial.content)
        form = root.find("form")
        if not form or str(form.get("method")).lower() != "post":
            raise SourceSchemaError("Missing catalogue search form")
        fields = [s for s in root.select("select[name]") if "purchasestatusid" in s["name"].lower()
                  and any(o.get_text(strip=True) == LABEL for o in s.select('option[value="7"]'))]
        if len(fields) != 1 or not root.find("input", attrs={"name": SEARCH_BUTTON_FIELD}):
            raise SourceSchemaError("Missing application acceptance controls")
        client.acceptance_field = fields[0]["name"]
        data = _successful_search_form_data(root)
        data[SEARCH_BUTTON_FIELD] = "Искать торги"
    else:
        data = dict(kwargs.pop("data"))
    data[client.acceptance_field] = "7"
    response = client._plain_read("post", url, data=data, **kwargs)
    verify_selected(response, client.acceptance_field, "7")
    return response
