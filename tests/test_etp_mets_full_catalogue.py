from __future__ import annotations

from pathlib import Path

import pytest

from bankrotai.connectors.registry.mets_public import APARTMENTS_URL
from bankrotai.services.etp_mets_full_catalogue import (
    MetsCatalogueScanError,
    probe_mets_first_middle_last,
    probe_mets_pages,
    run_two_independent_passes,
    scan_complete_mets_catalogue,
)


def test_windows_runner_imports_scanner_from_checked_out_source() -> None:
    script = (
        Path(__file__).parents[1] / "scripts" / "run-mets-full-readonly-no-vpn.ps1"
    ).read_text(encoding="utf-8-sig")

    assert "$sourceRoot = Join-Path $repo 'src'" in script
    assert "$env:PYTHONPATH = $sourceRoot" in script
    assert "git.exe -C $repo rev-parse HEAD" in script
    assert "Remove-Item Env:PYTHONPATH" in script


def _card(
    identity: str,
    *,
    price: str = "100.00",
    status: str = "Торги в стадии приема заявок",
    title: str | None = None,
) -> str:
    trade, lot = identity.split("-")
    title = title or f"Имущество {identity}"
    return f"""
    <div class="card-so" itemprop="offers">
      <a class="search-comp-item" itemprop="url" href="{identity}">Открыть</a>
      <div class="comp-info-description">
        <div class="comp-title" itemprop="name">{title}</div>
        <div class="comp-regnumber">{trade}-МЭТС, Лот №{lot}</div>
        <div class="comp-type">Торги по банкротству. {status}</div>
      </div>
      <div itemprop="price" content="{price}">{price}</div>
    </div>
    """


def _html(
    page: int,
    identities: list[str],
    *,
    total: int,
    next_page: int | None,
    categories: tuple[str, ...] = ("36", "34", "39", "37", "38", "28", "41", "11"),
    statuses: tuple[str, ...] = ("0", "1"),
    prices: tuple[str, ...] | None = None,
    next_href: str | None = None,
    selected_page_visible: bool = True,
    paginator_count: int = 1,
) -> str:
    price_values = prices or tuple("100.00" for _ in identities)
    category_options = "".join(
        f'<option value="{value}" selected>{value}</option>' for value in categories
    )
    status_options = "".join(
        f'<option value="{value}" selected>{value}</option>' for value in statuses
    )
    next_link = ""
    if next_page is not None:
        next_href = next_href or (
            f"/search?q=eyJzZWFyY2hfY2F0ZWdvcnkiOiIzNiwzNCwzOSwzNywzOCwyOCw0MSwxMSJ9"
            f"&amp;page={next_page}"
        )
        next_link = (
            '<a class="next link" aria-label="Следующая страница" '
            f'href="{next_href}"></a>'
        )
    page_marker = (
        f'<span class="active">{page}</span>'
        if selected_page_visible
        else f"<span>{page}</span>"
    )
    paginators = "".join(
        f'<div class="paginator">{page_marker}{next_link}</div>'
        for _ in range(paginator_count)
    )
    return f"""
    <html><head><meta itemprop="offerCount" content="{total}"></head><body>
      <select name="search_category" multiple>{category_options}</select>
      <select name="stat" multiple>{status_options}</select>
      <div class="search-results-info"><div class="value">{total}</div></div>
      {paginators}
      {''.join(_card(identity, price=price) for identity, price in zip(identities, price_values))}
    </body></html>
    """


class _Response:
    status_code = 200
    headers = {"Content-Type": "text/html; charset=UTF-8"}

    def __init__(self, html: str, url: str) -> None:
        self.text = html
        self.content = html.encode()
        self.url = url


class _RedirectResponse:
    status_code = 308
    text = ""
    content = b""
    headers = {"Location": f"{APARTMENTS_URL}&page=155"}

    def __init__(self, url: str) -> None:
        self.url = url


class _Session:
    def __init__(self, pages: list[str]) -> None:
        self.pages = pages
        self.calls: list[str] = []
        self.closed = False

    def get(self, url, *, timeout, allow_redirects, headers):
        assert timeout == (5, 25)
        assert allow_redirects is False
        assert headers["Accept"] == "text/html"
        assert headers["User-Agent"] == "TORGI-METS-full-readonly-audit/1"
        self.calls.append(url)
        return _Response(self.pages[len(self.calls) - 1], url)

    def close(self) -> None:
        self.closed = True


class _ProbeSession(_Session):
    def get(self, url, *, timeout, allow_redirects, headers):
        if len(self.calls) == len(self.pages):
            self.calls.append(url)
            return _RedirectResponse(url)
        return super().get(
            url, timeout=timeout, allow_redirects=allow_redirects, headers=headers,
        )


def _good_pages(*, last_price: str = "300.00") -> list[str]:
    return [
        _html(1, ["244381-1", "244360-1"], total=3, next_page=2),
        _html(2, ["215028-291"], total=3, next_page=None, prices=(last_price,)),
    ]


def test_full_selected_catalogue_walk_proves_incomplete_terminal_page() -> None:
    session = _Session(_good_pages())
    report = scan_complete_mets_catalogue(
        session, max_pages=10, delay_seconds=0,
    )
    assert session.calls == [APARTMENTS_URL, f"{APARTMENTS_URL}&page=2"]
    assert report["reported_total"] == 3
    assert report["unique_lot_ids"] == 3
    assert report["observed_card_count"] == 3
    assert report["advertised_observed_delta"] == 0
    assert report["observed_to_advertised_ratio"] == 1.0
    assert report["cross_page_duplicate_count"] == 0
    assert report["cross_page_duplicate_rate"] == 0.0
    assert report["last_page"] == 2
    assert report["last_page_proven"] is True
    assert report["computed_next_after_pages"] == []
    assert report["complete_selected_filter_inventory"] is True
    assert report["catalogue_prices_verified"] is True
    assert report["catalogue_statuses_verified"] is True
    assert report["complete_source_inventory"] is False
    assert report["category_scope_complete"] is False
    assert report["omitted_property_category_ids"] == ["40"]
    assert report["detail_validation_proven"] is False
    assert report["production_database_writes"] == 0
    assert report["archival_allowed"] is False
    assert report["reconcile_missing"] is False
    assert report["geocoding"] is False
    assert report["map_publication"] is False
    assert "244381-1" not in str(report)


def test_reported_total_continues_after_premature_missing_next() -> None:
    pages = [
        _html(
            1,
            ["244381-1", "244360-1"],
            total=3,
            next_page=None,
            paginator_count=2,
        ),
        _html(
            2,
            ["215028-291"],
            total=3,
            next_page=None,
            paginator_count=2,
        ),
    ]
    session = _Session(pages)
    report = scan_complete_mets_catalogue(
        session, max_pages=10, delay_seconds=0,
    )

    assert session.calls == [APARTMENTS_URL, f"{APARTMENTS_URL}&page=2"]
    assert report["unique_lot_ids"] == 3
    assert report["last_page_proven"] is True
    assert report["computed_next_after_pages"] == [1]
    assert report["pages"][0]["ui_next_page"] is None
    assert report["pages"][0]["next_source"] == "reported_total"
    assert report["pages"][1]["next_source"] == "terminal"


def test_all_duplicate_paginators_must_agree_on_active_page() -> None:
    pages = [
        _html(
            1,
            ["244381-1", "244360-1"],
            total=3,
            next_page=2,
            paginator_count=2,
        ),
        _html(
            2,
            ["215028-291"],
            total=3,
            next_page=None,
            paginator_count=2,
        ),
    ]
    report = scan_complete_mets_catalogue(
        _Session(pages), max_pages=10, delay_seconds=0,
    )
    assert report["last_page_proven"] is True

    valid_first = pages[0]
    pages[0] = _html(
        1,
        ["244381-1", "244360-1"],
        total=3,
        next_page=2,
        selected_page_visible=False,
        paginator_count=2,
    )
    with pytest.raises(
        MetsCatalogueScanError,
        match=r'page 1 is not visibly selected; paginator=.*"active_count": 0',
    ):
        scan_complete_mets_catalogue(_Session(pages), delay_seconds=0)

    conflicting = valid_first.replace(
        '<span class="active">1</span>',
        '<span class="active">2</span>',
        1,
    )
    with pytest.raises(MetsCatalogueScanError, match="page 1 is not visibly selected"):
        scan_complete_mets_catalogue(_Session([conflicting]), delay_seconds=0)


def test_duplicate_paginator_next_controls_must_agree() -> None:
    page = _html(
        1,
        ["244381-1", "244360-1"],
        total=3,
        next_page=2,
        paginator_count=2,
    )
    inconsistent = page.replace('aria-label="Следующая страница"', "", 1)
    with pytest.raises(MetsCatalogueScanError, match="next controls disagree"):
        scan_complete_mets_catalogue(_Session([inconsistent]), delay_seconds=0)


def test_tail_probe_reports_only_bounded_hashed_structure() -> None:
    pages = [
        _html(152, ["244381-1"], total=3059, next_page=None, paginator_count=2),
        _html(153, ["244360-1"], total=3059, next_page=None, paginator_count=2),
        _html(154, ["244381-1"], total=3059, next_page=None, paginator_count=2),
    ]
    report = probe_mets_pages([152, 153, 154, 156], _ProbeSession(pages))

    assert report["mode"] == "tail_readonly_probe"
    assert report["requested_pages"] == [152, 153, 154, 156]
    assert [item["canonical_id_count"] for item in report["results"][:3]] == [1, 1, 1]
    assert report["results"][0]["canonical_ids_sha256"] == report["results"][2]["canonical_ids_sha256"]
    assert report["results"][0]["canonical_ids_sha256"] != report["results"][1]["canonical_ids_sha256"]
    assert report["results"][0]["paginators"] == [
        {"active_texts": ["152"], "next_pages": []},
        {"active_texts": ["152"], "next_pages": []},
    ]
    assert report["results"][3] == {
        "page": 156,
        "http_status": 308,
        "redirect": {"path": "/search", "page": "155", "filter_preserved": True},
    }
    assert "244381-1" not in str(report)
    assert report["production_database_writes"] == 0
    assert report["archival_allowed"] is False


def test_two_matching_independent_passes_close_sessions() -> None:
    sessions = [_Session(_good_pages()), _Session(_good_pages())]
    report = run_two_independent_passes(
        lambda: sessions.pop(0), max_pages=10, delay_seconds=0,
    )
    assert report["passes_match"] is True
    assert report["last_page_proven_twice"] is True
    assert report["filters_proven_twice"] is True
    assert report["catalogue_prices_and_statuses_proven_twice"] is True
    assert report["complete_selected_filter_inventory_twice"] is True
    assert report["complete_source_inventory"] is False
    assert sessions == []


def test_two_passes_include_price_and_status_in_stability_digest() -> None:
    sessions = [
        _Session(_good_pages(last_price="300.00")),
        _Session(_good_pages(last_price="301.00")),
    ]
    report = run_two_independent_passes(
        lambda: sessions.pop(0), max_pages=10, delay_seconds=0,
    )
    assert report["passes_match"] is False
    assert report["last_page_proven_twice"] is False


def test_cross_page_duplicate_identity_is_rejected() -> None:
    pages = [
        _html(1, ["244381-1", "244360-1"], total=3, next_page=2),
        _html(2, ["244381-1"], total=3, next_page=None),
    ]
    with pytest.raises(MetsCatalogueScanError, match="cross-page duplicate"):
        scan_complete_mets_catalogue(_Session(pages), delay_seconds=0)


@pytest.mark.parametrize(
    "categories,statuses,match",
    [
        (("36", "34"), ("0", "1"), "category filter"),
        (("36", "34", "39", "37", "38", "28", "41", "11"), ("1",), "status filter"),
    ],
)
def test_selected_filter_mismatch_is_rejected(categories, statuses, match) -> None:
    page = _html(
        1, ["244381-1"], total=1, next_page=None,
        categories=categories, statuses=statuses,
    )
    with pytest.raises(MetsCatalogueScanError, match=match):
        scan_complete_mets_catalogue(_Session([page]), delay_seconds=0)


def test_next_link_must_preserve_exact_filter_and_page() -> None:
    bad = _html(
        1,
        ["244381-1", "244360-1"],
        total=3,
        next_page=2,
        next_href="/search?q=different&page=2",
    )
    with pytest.raises(MetsCatalogueScanError, match="does not preserve"):
        scan_complete_mets_catalogue(_Session([bad]), delay_seconds=0)


def test_full_sized_terminal_page_is_not_claimed_as_proven() -> None:
    pages = [
        _html(1, ["244381-1", "244360-1"], total=4, next_page=2),
        _html(2, ["215028-291", "215028-294"], total=4, next_page=None),
    ]
    with pytest.raises(MetsCatalogueScanError, match="incomplete final page"):
        scan_complete_mets_catalogue(_Session(pages), delay_seconds=0)


def test_identity_registration_and_catalogue_status_are_fail_closed() -> None:
    bad_identity = _good_pages()[0].replace(
        "244381-МЭТС, Лот №1", "244382-МЭТС, Лот №1", 1
    )
    with pytest.raises(MetsCatalogueScanError, match="registration contradicts"):
        scan_complete_mets_catalogue(_Session([bad_identity]), delay_seconds=0)

    bad_status = _good_pages()[0].replace(
        "Торги в стадии приема заявок", "Торги завершены", 1
    )
    with pytest.raises(MetsCatalogueScanError, match="unexpected selected-scope status"):
        scan_complete_mets_catalogue(_Session([bad_status]), delay_seconds=0)



def test_user_captured_eight_category_snapshot_5144_pages_one_and_ten() -> None:
    """8-Nov-2026 browser HTML: 5,144 filtered, 20/page, two paginators.

    Snapshot total is evidence for this dated fixture, not a hard-coded limit
    on production: tomorrow's genuine catalogue may contain a different total.
    The separate 11,503 count in the screenshot was without these filters.
    """
    from bankrotai.services.etp_mets_full_catalogue import _parse_page

    identities = [f"244600-{lot}" for lot in range(1, 21)]
    first = _parse_page(
        _html(1, identities, total=5144, next_page=2, paginator_count=2), 1,
    )
    tenth = _parse_page(
        _html(10, identities, total=5144, next_page=11, paginator_count=2), 10,
    )
    assert first["total"] == tenth["total"] == 5144
    assert len(first["observations"]) == len(tenth["observations"]) == 20
    assert first["next_page"] == 2
    assert tenth["next_page"] == 11
    assert (5144 + 19) // 20 == 258


def test_user_eight_category_filter_includes_land_but_excludes_transport() -> None:
    import base64
    import json
    from urllib.parse import parse_qs, urlsplit

    from bankrotai.services.etp_mets_full_catalogue import (
        OMITTED_PROPERTY_CATEGORY_IDS,
        SELECTED_CATEGORY_IDS,
        SELECTED_STATUS_IDS,
    )

    q = parse_qs(urlsplit(APARTMENTS_URL).query)["q"][0]
    selected = json.loads(base64.urlsafe_b64decode(q + "=" * (-len(q) % 4)))
    assert selected == {"search_category": "36,34,39,37,38,28,41,11"}
    assert SELECTED_CATEGORY_IDS == ("36", "34", "39", "37", "38", "28", "41", "11")
    assert SELECTED_STATUS_IDS == ("0", "1")
    assert "40" in OMITTED_PROPERTY_CATEGORY_IDS
    assert not ({"1", "3", "4", "5", "6", "8", "15", "16", "17"} & set(SELECTED_CATEGORY_IDS))


def test_first_middle_last_page_probe_reports_observed_count_and_duplicate_rate():
    pages = [
        _html(1, ["244381-1", "244360-1"], total=5, next_page=2),
        _html(3, ["244381-1", "244363-1"], total=5, next_page=4),
        _html(5, ["244364-1"], total=5, next_page=None),
    ]
    report = probe_mets_pages([1, 3, 5], _Session(pages))

    assert report["requested_pages"] == [1, 3, 5]
    assert [item["page"] for item in report["results"]] == [1, 3, 5]
    assert [item["http_status"] for item in report["results"]] == [200, 200, 200]
    assert [item["reported_total"] for item in report["results"]] == [5, 5, 5]
    assert [item["canonical_id_count"] for item in report["results"]] == [2, 2, 1]
    assert [item["paginators"][0]["active_texts"] for item in report["results"]] == [
        ["1"], ["3"], ["5"],
    ]
    assert report["observed_card_count"] == 5
    assert report["observed_unique_ids"] == 4
    assert report["duplicate_count"] == 1
    assert report["duplicate_rate"] == 0.2
    assert report["production_database_writes"] == 0
    assert report["archival_allowed"] is False


def test_first_middle_last_probe_derives_page_numbers_from_advertised_total():
    pages = [
        _html(1, ["244381-1", "244360-1"], total=9, next_page=2),
        _html(1, ["244381-1", "244360-1"], total=9, next_page=2),
        _html(3, ["244363-1", "244364-1"], total=9, next_page=4),
        _html(5, ["244365-1"], total=9, next_page=None),
    ]
    session = _Session(pages)
    report = probe_mets_first_middle_last(session)

    assert report["page_numbers"] == [1, 3, 5]
    assert report["first_page"] == 1
    assert report["middle_page"] == 3
    assert report["last_page"] == 5
    assert report["advertised_total"] == 9
    assert report["page_size"] == 2
    assert report["pages_verified"] == 3
    assert report["observed_sample_card_count"] == 5
    assert report["observed_sample_unique_ids"] == 5
    assert report["sample_duplicate_count"] == 0
    assert report["sample_duplicate_rate"] == 0.0
    assert report["first_middle_last_verified"] is True
    assert report["selected_filters_verified"] is True
    assert report["production_database_writes"] == 0
    assert report["archival_allowed"] is False


def test_first_middle_last_probe_rejects_duplicate_identity_between_sampled_pages():
    pages = [
        _html(1, ["244381-1", "244360-1"], total=9, next_page=2),
        _html(1, ["244381-1", "244360-1"], total=9, next_page=2),
        _html(3, ["244381-1", "244364-1"], total=9, next_page=4),
        _html(5, ["244365-1"], total=9, next_page=None),
    ]
    with pytest.raises(MetsCatalogueScanError, match="duplicate lot identities"):
        probe_mets_first_middle_last(_Session(pages))
