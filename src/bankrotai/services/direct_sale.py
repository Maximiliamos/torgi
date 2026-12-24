"""Sale methods are publication evidence, never inferred from missing clocks."""
from datetime import datetime, timedelta, timezone
import json
import re

from bs4 import BeautifulSoup
import requests

KEY = "vtb_method_v1"
_URL = re.compile(r"https://komission\.vtb\.ru/detail-page/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})")
_METHODS = {"прямая продажа", "моя цена", "продажа без торгов", "прямая реализация",
            "продажа без проведения торгов", "directsale", "myprice"}
_FIELDS = ("saleMethod", "sale_method", "sale_type", "saleType", "способ продажи",
           "способ реализации", "форма продажи", "trade_form", "trade_type", "auction_type", "source_auction_process")


def normalized(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("title") or value.get("code")
    return " ".join(str(value or "").casefold().replace("_", "").split()).strip(' «»"“”')


def vtb_url(raw):
    links = {v for v in (raw.get("etp_url"), raw.get("trade_link"), raw.get("primary_auction_url"))
             if isinstance(v, str) and _URL.fullmatch(v)}
    return links.pop() if len(links) == 1 else None


def last_check(row, raw):
    record = raw.get(KEY)
    if (isinstance(record, dict) and record.get("url") and record["url"] == vtb_url(raw)
            and record.get("source") == row.source_system
            and record.get("external_id") == getattr(row, "external_id", None)):
        try:
            checked = datetime.fromisoformat(record["checked"])
            if checked.tzinfo and checked <= datetime.now(timezone.utc):
                return checked
        except (TypeError, KeyError, ValueError):
            pass
    return None


def direct_sale(row, raw, original, refreshed):
    if row.source_system in {"fedresurs.ru", "tbankrot.ru"}:
        return False
    checked = last_check(row, raw)
    if checked and datetime.now(timezone.utc) - checked < timedelta(days=3) and raw[KEY].get("method"):
        return (normalized(raw[KEY]["method"]) in _METHODS
                and not any(getattr(row, field, None) for field in
                            ("auction_at", "application_start_at", "application_deadline")))
    values = [normalized(v) for v in (refreshed, getattr(row, "auction_type", None), original.get("biddForm"))]
    for data in (raw, original):
        values.extend(normalized(data.get(k)) for k in _FIELDS)
        for key in ("description", "trade_type", "sale_conditions"):
            value = data.get(key)
            if isinstance(value, str) and ":" in value and ("способ" in value.casefold() or "форма продажи" in value.casefold()):
                values.extend(normalized(x) for x in re.findall(
                    r"(?im)^[ \t]*(?:способ продажи|способ реализации|форма продажи)\s*:\s*([^\r\n]+)", value))
    if not _METHODS.intersection(values):
        return False
    return not any(re.search(r"аукцион|конкурс|публичн\w*\s+предлож|auction|publicoffer|торги$|минимально допустим", v)
                   for v in values if v != "коммерческие торги")


def parse_method(html, url, *, schedule=None):
    """Read Nuxt scalar arguments without executing the publication script."""
    match = _URL.fullmatch(url)
    if not match:
        return None
    scripts = [s.get_text().strip() for s in BeautifulSoup(html, "html.parser").find_all("script")
               if s.get_text().strip().startswith("window.__NUXT__=")]
    if len(scripts) != 1:
        return None
    script, _, args = scripts[0].rpartition("}}(")
    header = re.match(r'window\.__NUXT__=\(function\(([a-zA-Z,]+)\)\{return \{layout:"default",data:\[\{item:\{rowId:', script)
    if not header or not args.endswith("));"):
        return None
    try:
        values = json.loads("[" + args[:-3] + "]")
        params = dict(zip(header[1].split(","), values, strict=True))
    except (ValueError, RecursionError):
        return None
    strings = []

    def store(m):
        strings.append(m[0])
        return f"@{len(strings)-1}"

    body = re.sub(r'"(?:[^"\\]|\\.)*"', store, script[header.end():])

    def scalar(token):
        if token.startswith("@"):
            return json.loads(strings[int(token[1:])])
        return params.get(token)

    fields = re.findall(r"(?:^|,saleMethod:)(@[0-9]+|[a-zA-Z]+)(?=[,}])", body)
    if len(fields) != 2 or not body.startswith(fields[0] + ","):
        return None
    try:
        method = scalar(fields[1])
        if scalar(fields[0]) == match[1] and isinstance(method, str):
            if schedule is not None and normalized(method) == "торги":
                # Mask strings first. Only the top-level item description is evidence.
                level = 0
                descriptions = []
                for token in re.finditer(r"[{}\[\]]|,description:(@[0-9]+|[a-zA-Z]+)(?=[,}])", body):
                    if token[1]:
                        if level == 0:
                            descriptions.append(scalar(token[1]))
                    else:
                        level += 1 if token[0] in "[{" else -1
                        if level < 0:
                            break
                if len(descriptions) == 1 and isinstance(descriptions[0], str):
                    schedule.update(description_dates(descriptions[0]))
            return method[:100]
    except (ValueError, IndexError):
        pass
    return None


def description_dates(description):
    labels = {
        "application_start_at": r"дата(?: и время)? начала приема заявок",
        "application_deadline": r"дата(?: и время)? окончания приема заявок",
        "auction_at": r"начало подачи предложений о цене имущества",
    }
    found = {}
    for line in BeautifulSoup(description, "html.parser").stripped_strings:
        for part in line.splitlines():
            text = " ".join(part.casefold().replace("ё", "е").split())
            for key, label in labels.items():
                if not re.match(label, text):
                    continue
                prefix = r"(?:по )?" if key == "application_deadline" else r"(?:с )?"
                stamp = re.fullmatch(label + r"\s*:?\s*" + prefix + r"(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}) "
                                     r"(?:по мск|\(по мск\)|\(московское время мск\))\s*[.;]?", text)
                if not stamp or key in found:
                    return {}
                try:
                    found[key] = datetime.strptime(stamp[1], "%d.%m.%Y %H:%M")
                except ValueError:
                    return {}
    timeline = [found[k] for k in labels if k in found]
    if any(a >= b for a, b in zip(timeline, timeline[1:])):
        return {}
    return {k: v.isoformat() for k, v in found.items()}


def verified_vtb_clock(row, field):
    raw = row.raw_data or {}
    checked = last_check(row, raw)
    if not checked or datetime.now(timezone.utc) - checked > timedelta(days=3):
        return None
    record = raw[KEY]
    if normalized(record.get("method")) != "торги" or any(
        getattr(row, k, None) for k in ("application_start_at", "application_deadline", "auction_at")
    ):
        return None
    clocks = record.get("schedule")
    return clocks.get(field) if isinstance(clocks, dict) else None


def fetch_method(url):
    if not _URL.fullmatch(url):
        raise ValueError("Invalid VTB publication URL")
    with requests.get(url, timeout=(4, 8), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise requests.RequestException("Unexpected VTB response")
        schedule: dict[str, str] = {}
        method = parse_method(response.content, url, schedule=schedule)
        return method, schedule
