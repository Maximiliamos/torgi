"""Collect verified public bankruptcy cards in local Chrome for the home ingestion worker."""
from __future__ import annotations

import json
import time
from pathlib import Path

from bankrotai.connectors.etp_sources import sberbank_ast_contract as sber
from bankrotai.connectors.etp_sources import sberbank_ast_detail as detail
from bankrotai.connectors.etp_sources.chrome_live import navigate


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def collect_sber(context, folder: Path, existing: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    page = context.new_page()
    root = "https://www.sberbank-ast.ru/"
    response = page.goto(root, wait_until="domcontentloaded", timeout=45000)
    if not response or response.status != 200 or page.url != root:
        raise RuntimeError("Sberbank catalogue unavailable")
    keys = {}
    number = 1
    while number <= 100:
        path = folder / f"catalog-{number}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            time.sleep(2)
            result = page.evaluate("""async ([url, body]) => {
                const r = await fetch(url, {method: 'POST', redirect:'error',
                    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
                if (!r.ok) throw Error('Catalogue HTTP ' + r.status);
                return await r.json();
            }""", list(sber.build_catalogue_request(number)))
            data = result
        batch = sber.parse_catalogue_page(data, page=number)
        save(path, data)
        keys.update(dict.fromkeys(lot.external_id for lot in batch.lots))
        print("catalog", number, batch.api_total_reported, len(keys), flush=True)
        if not batch.next_page:
            break
        number = batch.next_page
    page.close()
    keys.update(dict.fromkeys(existing))
    save(folder / "keys.json", {"keys": list(keys)})
    from playwright.sync_api import TimeoutError as BrowserTimeout
    timeouts = 0
    for index, key in enumerate(keys):
        url = sber.detail_url_from_external_id(key)
        path = folder / (key.split(":")[1] + ".json")
        if path.exists():
            continue
        time.sleep(2)
        card = context.new_page()
        try:
            def is_card(response):
                return response.url == detail.GOODS_CARD_API and response.request.method == "POST" and (
                    response.request.post_data_json or {}
                ).get("windowCode") == url.split(".ru", 1)[1]

            with card.expect_response(is_card, timeout=35000) as event:
                navigate(card, url)
                if "действия блокированы" in card.locator("body").inner_text(timeout=5000).lower():
                    raise RuntimeError("Sberbank refused the request")
            if event.value.status != 200:
                raise RuntimeError(f"GoodsCard HTTP {event.value.status}")
            if card.url != url:
                raise RuntimeError("GoodsView identity changed")
            data = event.value.json()
            timeouts = 0
            lot = detail.parse_goods_card(data, external_id=key)
            save(path, data)
            print(index, key, lot.current_price, lot.raw_data.get("source_status_label"), flush=True)
        except BrowserTimeout:
            text = card.locator("body").inner_text(timeout=5000).casefold()
            if any(m in text for m in ("блокирован", "captcha", "доступ ограничен", "проверка браузера")):
                raise RuntimeError("Provider verification or refusal") from None
            timeouts += 1
            print("timeout", key, flush=True)
            if timeouts >= 2:
                raise
        except (ValueError, KeyError) as exc:
            print("invalid", key, str(exc)[:150], flush=True)
        finally:
            card.close()
