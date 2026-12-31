from unittest.mock import Mock

import pytest

from bankrotai.services import nspdmps


@pytest.mark.parametrize("body,shape", [
    ('[]', "nested_empty_list"),
    ('[{"cadnum":"77:01:1:1","full_name":"private example","actual":true,"type":"BUILDING"}]',
     "nested_tooltip_shape"),
    ('[{"error":"private example"}]', "nested_unknown_list"),
    ('{"message":"private example"}', "nested_object"),
    ('<html>private example</html>', "html_like"),
    ('private example', "non_json_text"),
    ('[broken private example', "invalid_nested_json"),
    (' ', "empty"),
    ('x' * 131_073, "oversize"),
], ids=['empty_list','known_schema','unknown_list','object','html','plain','invalid','empty','oversize'])
def test_string_response_remains_operational_not_normal_data(monkeypatch, body, shape):
    response = Mock(status_code=200)
    response.json.return_value = body
    failure, success, log = Mock(), Mock(), Mock()
    monkeypatch.setattr(nspdmps, "_next", 0)
    monkeypatch.setattr(nspdmps, "require_provider", Mock())
    monkeypatch.setattr(nspdmps, "cadastral_get", Mock(return_value=response))
    monkeypatch.setattr(nspdmps, "record_provider_failure", failure)
    monkeypatch.setattr(nspdmps, "record_provider_success", success)
    monkeypatch.setattr(nspdmps.logger, "warning", log)
    with pytest.raises(nspdmps.GeoProviderUnavailable) as error:
        nspdmps._get("tooltips", {"text": "private example"})
    assert error.value.category == "provider_protocol"
    assert f"inner_shape={shape}" in str(error.value)
    assert "private example" not in str(error.value) + str(log.call_args_list)
    failure.assert_called_once_with("nspdmps_tooltips", "provider_protocol")
    success.assert_not_called()
    log.assert_called_with("NSPDMPS tooltips string structure: inner_shape=%s", shape)


def test_deep_json_never_returns_data_or_leaks_text():
    assert nspdmps._tooltip_string_shape("[" * 1200 + "]" * 1200) in {
        "invalid_nested_json", "nested_unknown_list",
    }
