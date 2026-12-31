"""Exact native Fabrikant offer stages, independent of sale-level prices."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit, urljoin

from bs4 import BeautifulSoup, Tag


_START = "дата начала этапа приема заявок"
_END = "дата завершения этапа приема заявок"
_NUMBER = "номер этапа"
_PRICE = "начальная цена"
_DEPOSIT = "размер задатка"
_REQUIRED = {_START, _END, _NUMBER, _PRICE, _DEPOSIT}
_STAGE = re.compile(r"stage-([1-9]\d{0,2})")
# The provider's observed forward 2026/27 stage clocks and UNIX instants
# agree in Europe/Moscow (UTC+3); reject any offset/date disagreement.
_MOSCOW = timezone(timedelta(hours=3))


def _clean(value: str) -> str:
    return " ".join(value.split())


def _clock(cell: Tag, index: int, field: str) -> datetime | None:
    value = _clean(cell.get_text(" ", strip=True))
    nodes = cell.select("input[type=hidden][name]")
    expected = f"proposal_stages[{index}][{field}]"
    if len(nodes) != 1 or nodes[0].get("name") != expected:
        return None
    stamp = str(nodes[0].get("value") or "")
    if not re.fullmatch(r"\d{10}", stamp) or not re.fullmatch(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}", value):
        return None
    try:
        visible = datetime.strptime(value, "%d.%m.%Y %H:%M")
        if datetime.fromtimestamp(int(stamp), _MOSCOW).replace(tzinfo=None) == visible:
            return visible
    except (ValueError, OSError, OverflowError):
        pass
    return None


def _amount(cell: Tag, *, allow_zero: bool = False) -> Decimal | None:
    value = _clean(cell.get_text(" ", strip=True))
    match = re.fullmatch(r"(\d{1,14}(?: \d{3})*(?:[.,]\d{2})?) (?:\u0420\u043e\u0441\u0441\u0438\u0439\u0441\u043a\u0438\u0439 )?\u0440\u0443\u0431\u043b\u044c \(RUB\)", value, re.I)
    if not match:
        return None
    try:
        amount = Decimal(match[1].replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return None
    if not (0 <= amount < Decimal("10000000000000")) or (not allow_zero and not amount):
        return None
    return amount.quantize(Decimal("0.01"))


def native_offer_schedule(soup: BeautifulSoup, *, starts_at: datetime | None,
                          ends_at: datetime | None, procedure_id: str, lot_id: str) -> list[dict[str, str]] | None:
    """Only one complete, individually numbered native stage sequence.

    Displayed amounts are stage offers, never a top-level start/current price.
    Deliberately retain the application-window keys used by SistemaTorg: no
    automatic price transition is authorized on this evidence alone.
    """
    stages: list[tuple[int, Tag]] = []
    for table in soup.select("table[class]"):
        markers = [m for c in table.get("class", []) if (m := _STAGE.fullmatch(str(c)))]
        if markers:
            if len(markers) != 1:
                return None
            stages.append((int(markers[0][1]), table))
    if not 1 <= len(stages) <= 100 or starts_at is None or ends_at is None:
        return None
    container = stages[0][1].parent
    if not isinstance(container, Tag) or "dinamic-fields-items" not in container.get("class", []):
        return None
    panel = container.find_parent("div", class_="panel")
    if not isinstance(panel, Tag):
        return None
    identity_markers = panel.select("[data-lot-idc]")
    if len(identity_markers) != 1 or identity_markers[0].get("data-lot-idc") != lot_id:
        return None
    exact_path = f"/v2/trades/procedure/lot/view/{procedure_id}/{lot_id}"
    exact_link = False
    for anchor in soup.select("a[href]"):
        try:
            link = urlsplit(urljoin("https://www.fabrikant.ru", str(anchor.get("href"))))
        except ValueError:
            continue
        if (link.scheme == "https" and link.netloc in {"www.fabrikant.ru", "fabrikant.ru"}
                and not link.query and not link.fragment and link.path.rstrip("/") == exact_path):
            exact_link = True
            break
    if not exact_link:
        return None
    result: list[dict[str, str]] = []
    previous_end: datetime | None = None
    previous_price: Decimal | None = None
    for expected, (number, table) in enumerate(stages, 1):
        if number != expected or table.parent is not container:
            return None
        rows: dict[str, Tag] = {}
        for row in table.select("tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) != 2:
                return None
            label = _clean(cells[0].get_text(" ", strip=True)).casefold()
            if label not in _REQUIRED or label in rows:
                return None
            rows[label] = cells[1]
        if rows.keys() != _REQUIRED or _clean(rows[_NUMBER].get_text(" ", strip=True)) not in {"", str(number)}:
            return None
        start = _clock(rows[_START], number - 1, "proposal_date_start")
        end = _clock(rows[_END], number - 1, "proposal_date_stop")
        price = _amount(rows[_PRICE])
        deposit = _amount(rows[_DEPOSIT], allow_zero=True)
        if (start is None or end is None or end <= start or price is None or deposit is None
                or deposit > price or (previous_end is not None and start < previous_end)
                or (previous_price is not None and price > previous_price)):
            return None
        result.append({"stage_number": str(number), "application_start_at": start.isoformat(),
                       "application_deadline": end.isoformat(), "price": format(price, "f"),
                       "deposit": format(deposit, "f")})
        previous_end, previous_price = end, price
    if result[0]["application_start_at"] != starts_at.isoformat() or result[-1]["application_deadline"] != ends_at.isoformat():
        return None
    return result
