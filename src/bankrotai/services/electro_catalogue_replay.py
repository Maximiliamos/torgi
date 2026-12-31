"""Offline Electro catalogue-to-publication evidence. Never opens a network connection."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from bankrotai.connectors.etp_sources import electro_torgi as et
from bankrotai.services.real_estate_filter import REAL_ESTATE_CATEGORIES, is_real_estate_lot, is_sale_real_estate_lot
from bankrotai.services.source_eligibility_evidence import exclusion_reason


def receipt(path: Path) -> dict[str, Any]:
    return {"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest(),
            "file_mtime_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}


def raw_individual_ids(html: bytes, url: str) -> set[str]:
    """Exact canonical procedure links only, not guessed IDs from list positions."""
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.select("link[rel~=canonical][href]")
    lots = soup.select("#lots")
    if len(canonical) != 1 or urljoin(url, str(canonical[0].get("href", ""))) != url or len(lots) != 1:
        return set()
    parent = urlsplit(url)
    ids = set()
    for anchor in lots[0].select("a[href]"):
        link = urlsplit(urljoin(url, str(anchor.get("href", ""))))
        match = re.fullmatch(re.escape(parent.path) + r"/lots/([0-9]+)", link.path)
        if match and link.scheme == parent.scheme and link.netloc == parent.netloc and not link.query and not link.fragment:
            ids.add(match.group(1))
    return ids


def _publication_id(procedure: str, native_id: str) -> str:
    return f"{et.SOURCE}:{procedure}-{native_id}"


def replay_procedure(directory: Path, obs: et.ProcedureObservation, page: int) -> tuple[dict, list[dict]]:
    procedure = obs.identity.strip("/").replace("/", "-")
    parent = directory / f"{procedure}.html"
    parent_url = f"https://{et.HOST}{obs.identity}"
    result: dict[str, Any] = {"procedure": procedure, "page": page, "declared_positions": obs.lot_count,
        "listing_candidate_categories": dict(Counter(obs.candidate_categories)), "procedure_receipt": None,
        "procedure_result": "procedure_not_saved", "known_individual_ids": 0, "unknown_positions": obs.lot_count}
    rows: list[dict] = []
    if not parent.is_file():
        # Vehicle-only preview might explain a skip but never proves exact per-lot exclusion.
        result["listing_only_vehicle_hint"] = (len(obs.candidate_categories) == obs.lot_count
                                               and all(x == "vehicle" for x in obs.candidate_categories))
        return result, rows
    html = parent.read_bytes()
    result["procedure_receipt"] = receipt(parent)
    raw_ids = raw_individual_ids(html, parent_url)
    result["known_individual_ids"] = len(raw_ids)
    result["unknown_positions"] = max(0, obs.lot_count - len(raw_ids))
    result["extra_individual_ids"] = max(0, len(raw_ids) - obs.lot_count)
    detail = None
    try:
        detail = et.parse_procedure(html, url=parent_url, expected=obs, active_only=True)
        result["procedure_result"] = "parsed"
    except et.ElectroCatalogueError as exc:
        result["procedure_result"] = "procedure_rejected"
        result["procedure_reason"] = str(exc)
    active = {lot.native_id: lot for lot in detail.lots} if detail else {}
    for native_id in sorted(raw_ids | set(active)):
        external_id = _publication_id(procedure, native_id)
        individual = directory / f"{procedure}-{native_id}.html"
        row: dict[str, Any] = {"source": et.SOURCE, "id": external_id, "page": page, "procedure": procedure,
            "procedure_receipt": result["procedure_receipt"], "individual_receipt": receipt(individual) if individual.is_file() else None, "stage": "procedure",
            "outcome": "procedure_unverified", "reason": result.get("procedure_reason", "procedure_not_verified"),
            "property_candidate": None, "sale_property_confirmed": None}
        candidate = active.get(native_id)
        if detail and not candidate:
            # Only when the native procedure parser validated all declared rows.
            row.update(outcome="excluded", reason="native_lot_completed", property_candidate=None)
        elif detail and candidate:
            category = et.classify_etp_category(candidate.title)
            row["property_candidate"] = category in REAL_ESTATE_CATEGORIES
            row["candidate_category"] = category
            if not individual.is_file():
                row.update(stage="individual", outcome="unopened", reason="no_saved_individual_card")
            else:
                try:
                    lot = et.parse_individual_lot(individual.read_bytes(), url=candidate.url, procedure=detail)
                except et.ElectroCatalogueError as exc:
                    row.update(stage="individual", outcome="parser_rejected", reason=str(exc))
                else:
                    property_confirmed = is_real_estate_lot(lot)
                    sale_confirmed = is_sale_real_estate_lot(lot)
                    reason = exclusion_reason(lot) if not sale_confirmed else None
                    row.update(stage="individual", category=lot.category, property_confirmed=property_confirmed,
                               sale_property_confirmed=sale_confirmed,
                               outcome="sale_property_confirmed" if sale_confirmed else ("excluded" if reason else "review"),
                               reason=reason or ("exact_individual_property" if sale_confirmed else "exclusion_not_proven"))
        rows.append(row)
    return result, rows


def replay_electro(directory: Path) -> dict:
    """One saved capture, no current catalogue or map claims."""
    pages, procedures, rows = [], [], []
    issues: Counter[str] = Counter()
    seen: set[str] = set()
    signatures: set[tuple[str, ...]] = set()
    expected_page: int | None = 1
    files = sorted((p for p in directory.glob("list-*.html") if re.fullmatch(r"list-[1-9][0-9]*", p.stem)),
                   key=lambda p: int(p.stem.split("-")[1]))
    for path in files:
        number = int(path.stem.split("-")[1])
        page: dict[str, Any] = {"page": number, "receipt": receipt(path)}
        pages.append(page)
        if number != expected_page:
            issues["page_after_end_or_gap"] += 1
        try:
            batch = et.parse_catalogue_page(path.read_bytes(), url=et.LISTING_URL + (f"&page={number}" if number > 1 else ""),
                                            page=number)
        except et.ElectroCatalogueError as exc:
            issues["page_parser_rejected"] += 1
            page["reason"] = str(exc)
            expected_page = None
            continue
        expected_page = batch.next_page
        signature = tuple(sorted(obs.identity for obs in batch.procedures))
        if signature in signatures:
            issues["repeated_page_identity_set"] += 1
        signatures.add(signature)
        page.update(procedures=len(batch.procedures), declared_positions=sum(x.lot_count for x in batch.procedures),
                    next_page=batch.next_page, terminal_proven=batch.terminal_proven)
        for obs in batch.procedures:
            if obs.identity in seen:
                issues["repeated_procedure_identity"] += 1
                continue
            seen.add(obs.identity)
            procedure, individual = replay_procedure(directory, obs, number)
            procedures.append(procedure)
            rows.extend(individual)
    if not pages or expected_page is not None or not pages[-1].get("terminal_proven"):
        issues["terminal_not_proven"] += 1
    known = {row["id"] for row in rows}
    if len(known) != len(rows):
        issues["repeated_individual_identity"] += len(rows) - len(known)
    saved = {f"{et.SOURCE}:{p.stem}" for p in directory.glob("*.html")
             if re.fullmatch(r"(?:oaof|otpp|oacf|ztpp|ocof)-[0-9]+-[0-9]+", p.stem)}
    opened = {row["id"] for row in rows if row["individual_receipt"]}
    counters = {"listing_pages": len(pages), "unique_procedures": len(seen),
        "declared_positions": sum(p["declared_positions"] for p in procedures),
        "procedure_files": sum(p["procedure_receipt"] is not None for p in procedures),
        "unique_individual_ids": len(known), "unknown_positions": sum(p["unknown_positions"] for p in procedures),
        "unknown_positions_with_vehicle_preview_hint": sum(p["unknown_positions"] for p in procedures if p.get("listing_only_vehicle_hint")),
        "unknown_positions_without_vehicle_preview_hint": sum(p["unknown_positions"] for p in procedures if not p.get("listing_only_vehicle_hint")),
        "saved_individual_files": len(saved), "matched_saved_individual_files": len(opened),
        "unmatched_saved_individual_files": len(saved - opened),
        "sale_property_confirmed": sum(row["sale_property_confirmed"] is True for row in rows),
        "potential_property_not_confirmed": sum(row["property_candidate"] is True and row["sale_property_confirmed"] is not True
                                             and row["outcome"] != "excluded" for row in rows)}
    return {"source": et.SOURCE, "capture_scope": "saved_status_4_selected_filter",
            "timestamp_kind": "filesystem_mtime_not_provider_receipt", "catalogue_terminal_structure_verified": not issues,
            "full_individual_coverage_verified": not issues and counters["unknown_positions"] == 0
                and not (saved - opened) and not any(p.get("extra_individual_ids") for p in procedures)
                and all(row["outcome"] == "sale_property_confirmed" or (row["outcome"] == "excluded"
                    and (row["individual_receipt"] or row["reason"] == "native_lot_completed")) for row in rows),
            "counts": counters, "outcomes": dict(Counter(row["outcome"] for row in rows)),
            "issues": dict(issues), "unmatched_saved_individual_ids": sorted(saved - opened),
            "unopened_candidate_categories": dict(Counter(row.get("candidate_category") or "unknown" for row in rows if row["outcome"] == "unopened")),
            "explicit_exclusion_reasons": dict(Counter(row["reason"] for row in rows if row["outcome"] == "excluded")),
            "pages": pages, "procedures": procedures, "publications": rows}
