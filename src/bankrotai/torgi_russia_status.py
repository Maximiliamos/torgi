from __future__ import annotations

import re
from collections.abc import Iterable

# Structured status fields are labels, not descriptions. Exact phrases prevent a
# terminal word in application/interval text from closing the whole procedure.
_CLOSED_CODE = frozenset({
    "archived", "canceled", "cancelled", "closed", "completed", "expired", "failed", "finished",
})
_ACTIVE_CODE = frozenset({
    "active", "applications_submission", "open", "published", "scheduled",
})
_CLOSED_LABEL = re.compile(
    r"(?:(?:торги|аукцион|процедура|лот) )?"
    r"(?:завершен[оыа]?|окончен[оыа]?|закрыт[оыа]?|отменен[оыа]?|прекращен[оыа]?|"
    r"не состоял(?:ись|ся|ась|ось)|архив|снят[оыа]? с торгов|"
    r"продан[оыа]?|реализован[оыа]?)"
)
_ACTIVE_LABEL = re.compile(
    r"(?:прием заявок|(?:идет|открыт|начат) прием заявок|"
    r"идут торги|торги идут|проводятся торги|торги проводятся|"
    r"(?:(?:торги|аукцион|процедура|лот) )?(?:объявлен|опубликован|запланирован)[оыа]?)"
)


def _label(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").strip(" \t\r\n.:;").split())


def public_auction_status(source_status: object, *, history_only: bool = False) -> str:
    """Normalize only an explicit source label for the entire publication."""
    if history_only:
        return "archived"
    return _consensus([source_status])


def _known_statuses(source_status: object) -> set[str]:
    if isinstance(source_status, dict):
        # Visible text and code can disagree; do not drop such a conflict
        # when comparing structured data with the same card's DOM labels.
        return {
            status
            for key in ("title", "name", "status", "code")
            if isinstance((value := source_status.get(key)), str)
            for status in _known_statuses(value)
        }
    if not isinstance(source_status, str):
        return set()
    value = _label(source_status)
    if value in _CLOSED_CODE or _CLOSED_LABEL.fullmatch(value):
        return {"closed"}
    if value in _ACTIVE_CODE or _ACTIVE_LABEL.fullmatch(value):
        return {"active"}
    return set()


def _consensus(observations: Iterable[object]) -> str:
    known = {status for value in observations for status in _known_statuses(value)}
    return next(iter(known)) if len(known) == 1 else "unknown"


def exact_detail_status(source_status: object, labels: Iterable[tuple[str, str]]) -> str:
    """Use only scope-qualified status labels on an independently matched card."""
    return _consensus([
        source_status,
        *(value for label, value in labels
          if _label(label) in {"статус торгов", "статус аукциона", "статус процедуры", "статус лота"}),
    ])


def keep_verified_closure(lot, previous, observed_before: dict) -> None:
    """A shallow catalogue pass cannot undo a verified exact-card closure.

    An exact new active observation can reopen the same publication. A repeat
    with a different publication ID does not touch the original at all.
    """
    from bankrotai.services.incremental_detail_cache import parse_timestamp

    if (lot.source_system != "torgi-russia.ru" or not previous
            or (previous.source_system, previous.external_id) != (lot.source_system, lot.external_id)
            or not previous.is_archived or previous.archive_reason != "source_status"
            or public_auction_status(previous.source_status) != "closed"
            or public_auction_status(lot.auction_status) == "closed"):
        return
    proofs = observed_before.get("verified_source_fields")
    proof = proofs.get("auction_status") if isinstance(proofs, dict) else None
    if (isinstance(proof, dict) and proof.get("evidence_kind") == "parsed_exact_source_closure"
            and proof.get("source_system") == lot.source_system
            and proof.get("external_id") == lot.external_id
            and proof.get("source_url") == (previous.source_url or previous.lot_url)
            and proof.get("value") == "closed"):
        closed_at = parse_timestamp(proof.get("checked_at_utc"))
    elif (observed_before.get("detail_identity_verified") is True
            and observed_before.get("detail_external_id") == lot.external_id
            and public_auction_status(observed_before.get("auction_status")) == "closed"):
        closed_at = parse_timestamp(observed_before.get("detail_fetched_at"))
    else:
        return
    if closed_at is None:
        return
    raw = lot.raw_data or {}
    seen_at = parse_timestamp(raw.get("detail_fetched_at"))
    if (seen_at is not None and seen_at > closed_at
            and raw.get("detail_enrichment_status") == "success"
            and raw.get("detail_identity_verified") is True
            and raw.get("detail_external_id") == lot.external_id
            and public_auction_status(raw.get("auction_status")) == "active"):
        return
    lot.auction_status = "closed"
