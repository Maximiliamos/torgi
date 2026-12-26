import socket
from unittest.mock import Mock, patch

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NameResolutionError

from bankrotai.connectors.transient_http import read_with_dns_retry


def dns():
    cause = NameResolutionError("example.org", None, socket.gaierror(-5, "no address"))
    return requests.ConnectionError(MaxRetryError(None, "/", cause))


@patch("bankrotai.connectors.transient_http.time.sleep")
def test_read_only_dns_retry_preserves_delay_and_stops_on_response(sleep):
    response = requests.Response()
    response.status_code = 429
    send = Mock(side_effect=[dns(), response])
    assert read_with_dns_retry(send, method="get", gap=3) is response
    sleep.assert_called_once_with(3)
    assert send.call_count == 2


@patch("bankrotai.connectors.transient_http.time.sleep")
def test_dns_exhaustion_remains_fatal(sleep):
    send = Mock(side_effect=dns())
    with pytest.raises(requests.ConnectionError):
        read_with_dns_retry(send, method="get")
    assert send.call_count == 3 and sleep.call_count == 2


@pytest.mark.parametrize("method,error", [
    ("post", dns()), ("get", requests.ConnectionError("reset")), ("get", requests.exceptions.SSLError()),
    ("get", requests.Timeout()), ("get", requests.HTTPError()),
])
def test_no_retry_of_post_or_other_failures(method, error):
    send = Mock(side_effect=error)
    with pytest.raises(type(error)):
        read_with_dns_retry(send, method=method)
    assert send.call_count == 1
