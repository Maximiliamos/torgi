"""Read the remaining pages of an already authenticated-by-identity RAD timetable."""
import re
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import requests


def remaining_rows(scope, table, url, session, timeout):
    pager = scope.select_one(".ui-paginator")
    form = table.find_parent("form")
    if not pager or not form or form.get("id") != "formMain":
        return None
    widget = str(pager.parent.get("id", ""))
    action = str(form.get("action", ""))
    if (not re.fullmatch(r"formMain:j_idt\d+", widget)
            or not re.fullmatch(r"/e-auction/auctionLotProperty\.xhtml(?:;BKRJSESSION=[\w.-]+)?", action)):
        return None
    scripts = form.select(f'script[id="{widget}_s"]')
    states = form.select('input[name="javax.faces.ViewState"][value]')
    if len(scripts) != 1 or len(states) != 1:
        return None
    params = re.findall(r"rows:(\d{1,4}),rowCount:(\d{1,5}),page:0,", scripts[0].get_text())
    if len(params) != 1:
        return None
    size, total = map(int, params[0])
    rows = table.select("tbody tr")
    if (not 0 < size < total <= min(300, size * 10)
            or [r.get("data-ri") for r in rows] != [str(i) for i in range(size)]):
        return None
    state = states[0]["value"]
    extra = []
    for offset in range(size, total, size):
        if not state:
            return None
        data = {"javax.faces.partial.ajax": "true", "javax.faces.source": widget,
                "javax.faces.partial.execute": widget, "javax.faces.partial.render": widget,
                widget: widget, widget + "_pagination": "true", widget + "_first": str(offset),
                widget + "_rows": str(size), widget + "_encodeFeature": "true",
                "formMain": "formMain", "javax.faces.ViewState": state}
        time.sleep(1)
        try:
            response = session.post(urljoin(url, action), data=data, timeout=timeout, allow_redirects=False,
                                    headers={"Faces-Request": "partial/ajax", "X-Requested-With": "XMLHttpRequest",
                                             "Referer": url})
        except requests.RequestException:
            return None
        if response.status_code in {401, 403, 429, 451}:
            response.raise_for_status()
        if response.status_code != 200 or len(response.content) > 2_000_000:
            return None
        text = response.content.decode("utf-8", errors="replace")
        if "<partial-response" not in text or "<error" in text or "<redirect" in text:
            return None
        updates = re.findall(r'<update id="([^"]+)"><!\[CDATA\[(.*?)\]\]></update>', text, re.S)
        bodies = [v for k, v in updates if k == widget]
        if len(bodies) != 1:
            return None
        page = BeautifulSoup(bodies[0], "html.parser").select("tr")
        if [r.get("data-ri") for r in page] != [str(i) for i in range(offset, min(offset + size, total))]:
            return None
        extra.extend(page)
        states = [v for k, v in updates if "javax.faces.ViewState" in k]
        state = states[0] if len(states) == 1 else None
    return extra
