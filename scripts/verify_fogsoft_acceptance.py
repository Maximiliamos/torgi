"""Bounded read-only source walk: no persistence, no bidding, no credentials."""
import argparse
import json
import time

from bankrotai.connectors.etp_sources.zakazrf import ZakazRfReadonlyClient, UtenderReadonlyClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("zakazrf.ru", "utender.ru"))
    parser.add_argument("--max-pages", type=int, default=20, choices=range(1, 101))
    parser.add_argument("--detail-limit", type=int, default=3, choices=range(0, 501))
    args = parser.parse_args()
    client = (ZakazRfReadonlyClient if args.source == "zakazrf.ru" else UtenderReadonlyClient)(timeout=30)
    client.acceptance_only = True
    stats = dict(source=args.source, pages=0, unique_lots=0, catalogue_terminal=False,
                 catalogue_deadline=0, catalogue_auction=0, detail_attempts=0,
                 detail_failures=0, detail_start=0, detail_deadline=0,
                 detail_applicable_auction=0, detail_auction=0, conflicts=0)
    seen, entries = set(), []
    try:
        for page in range(1, args.max_pages + 1):
            if page > 1:
                time.sleep(2)
            result = client.search_page(page)
            if result.pagination not in {"terminal", "more"}:
                break
            if seen.intersection(lot.external_id for lot in result.items):
                raise ValueError("Repeated lot identities across pages")
            for lot in result.items:
                seen.add(lot.external_id)
                entries.append(lot)
                stats["catalogue_deadline"] += lot.application_deadline is not None
                stats["catalogue_auction"] += lot.auction_at is not None
            stats["pages"] += 1
            stats["unique_lots"] = len(seen)
            if result.pagination == "terminal":
                stats["catalogue_terminal"] = True
                break
        for lot in entries[:args.detail_limit]:
            time.sleep(2)
            stats["detail_attempts"] += 1
            try:
                detail = client.fetch_lot(lot.external_id)
            except Exception:
                stats["detail_failures"] += 1
                continue
            stats["detail_start"] += detail.application_start_at is not None
            stats["detail_deadline"] += detail.application_deadline is not None
            if ":public-offers-" not in lot.external_id:
                stats["detail_applicable_auction"] += 1
                stats["detail_auction"] += detail.auction_at is not None
            stats["conflicts"] += any(getattr(lot, key) is not None and getattr(detail, key) is not None
                                      and getattr(lot, key) != getattr(detail, key)
                                      for key in ("application_deadline", "auction_at"))
    except Exception as exc:
        stats["error_type"] = type(exc).__name__
    print(json.dumps(stats, ensure_ascii=False))
    return 0 if (stats["catalogue_terminal"] and not stats["detail_failures"]
                 and not stats["conflicts"] and not stats.get("error_type")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
