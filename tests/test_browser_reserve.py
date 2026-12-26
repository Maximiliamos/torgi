from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from bankrotai.services import browser_reserve as reserve

URL = "https://bidexpert.ru/bids/lot/?n=123456"
SHELL = b'<main id="root"></main><script src="/static/index.js"></script>'
DONE = '<main id="root">Лот № 123456 · 14.02.2027 · 123 000 ₽</main>'.encode()


def document():
    page = requests.Response()
    page.status_code = 200
    page.url = URL
    page.request = requests.Request("GET", URL).prepare()
    page.headers["Content-Type"] = "text/html; charset=utf-8"
    page._content = SHELL
    return page


@pytest.fixture
def renderer(monkeypatch, tmp_path):
    mock = Mock(return_value=DONE)
    monkeypatch.setenv("BANKROTAI_BROWSER_SPOOL", str(tmp_path))
    monkeypatch.setattr("bankrotai.services.browser_render.render", mock)
    monkeypatch.setattr("bankrotai.services.source_access_guard.require_source_access", lambda _: None)
    return mock


def test_registered_response_hook_reuses_original_document(renderer, tmp_path):
    session = requests.Session()
    connector = SimpleNamespace(client=SimpleNamespace(session=session))
    for _ in range(2):
        reserve.attach(connector, "bidexpert.ru")
    assert len(session.hooks["response"]) == 1
    response = requests.hooks.dispatch_hook("response", session.hooks, document())
    assert response.content == DONE
    renderer.assert_called_once_with("bidexpert.ru", URL, SHELL, None)
    assert next(tmp_path.rglob("*.html")).read_bytes() == DONE


@pytest.mark.parametrize("source", ["tbankrot.ru", "fedresurs.ru", "electro-torgi.ru", "unknown"])
def test_source_exclusions(source, renderer):
    assert not reserve.hosts(source)
    assert reserve.load(source, URL, SHELL) is None
    renderer.assert_not_called()


@pytest.mark.parametrize("status", [302, 401, 403, 429, 500])
def test_no_retry_of_denials_or_redirects(status, renderer):
    page = document()
    page.status_code = status
    assert reserve.response_hook("bidexpert.ru", page).content == SHELL
    renderer.assert_not_called()


def test_no_cross_origin_auth_or_captcha(renderer):
    for url in ["https://bidexpert.ru.invalid/", "https://user@bidexpert.ru/", "http://bidexpert.ru/"]:
        assert reserve.load("bidexpert.ru", url, SHELL) is None
    assert reserve.load("bidexpert.ru", URL, SHELL + b'<input name="captcha">') is None
    page = document()
    page.request.headers["Authorization"] = "test"
    reserve.response_hook("bidexpert.ru", page)
    page.request.headers.clear()
    page.request.method = "POST"
    reserve.response_hook("bidexpert.ru", page)
    renderer.assert_not_called()


def test_preserve_original_on_bad_browser_result(renderer):
    renderer.side_effect = [TimeoutError(), b"<h1>Access denied</h1>", SHELL, DONE]
    for _ in range(3):
        assert reserve.response_hook("bidexpert.ru", document()).content == SHELL
    assert reserve.load("bidexpert.ru", URL, b"<p>12.01.2026</p>" + SHELL) is None


def test_pause_rechecked_at_dispatch(renderer, monkeypatch):
    monkeypatch.setattr("bankrotai.services.source_access_guard.require_source_access",
                        Mock(side_effect=RuntimeError("paused")))
    assert reserve.load("bidexpert.ru", URL, SHELL) is None
    renderer.assert_not_called()


def test_broken_body_is_retried_by_source_before_any_render(renderer):
    from bankrotai.connectors.transient_http import request_with_retries

    class Interrupted:
        def stream(self, *args, **kwargs):
            yield b"<main>"
            raise requests.exceptions.ChunkedEncodingError("incomplete body")

    broken = document()
    broken.raw = Interrupted()
    broken._content = False
    fresh = document()
    pages = iter((broken, fresh))
    session = Mock()
    session.request.side_effect = lambda *a, **k: reserve.response_hook("bidexpert.ru", next(pages))
    session.get.side_effect = session.request.side_effect
    assert request_with_retries(session, "get", URL, delays=(0,)).content == DONE
    renderer.assert_called_once()
