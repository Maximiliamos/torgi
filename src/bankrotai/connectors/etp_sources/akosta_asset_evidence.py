"""Narrow, source-proven movable objects in Akosta's generic Other category."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit


def _norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


# Observed exact individual cards of 8925-ОАОФ (lots 10, 40, 80).
# Generic classifier Other or furniture-related words alone prove nothing.
_MOVABLE_NAMES = frozenset(map(_norm, (
    "Деревянный приставной столик",
    "Компактная прикроватная тумба из светлого дерева с тремя выдвижными ящиками",
    "Классический кожаный диван в стиле Честерфилд с характерной каретной стяжкой (капитоне) и закругленными подлокотниками",
)))
PROOF = "akosta_exact_movable_exclusion_v1"


def movable_receipt(*, external_id: str, url: str, title: str, description: str,
                    classifier: str, cadastral_number: str | None, address: str | None,
                    category: str) -> dict | None:
    """Only exact independently checked, single furniture object statements."""
    if (category != "other" or cadastral_number or address
            or _norm(classifier) != "банкротство / прочее"
            or _norm(title) != _norm(description) or _norm(title) not in _MOVABLE_NAMES):
        return None
    try:
        parts = urlsplit(url)
        args = parse_qs(parts.query, keep_blank_values=True, max_num_fields=2)
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.netloc != "www.akosta.info"
            or parts.path != "/akosta/lotCard.xhtml" or parts.fragment
            or set(args) != {"parm"} or len(args["parm"]) != 1):
        return None
    ident = re.fullmatch(r"akosta\.info:([0-9]+-[А-ЯЁ]{3,5}):([1-9][0-9]*):([0-9A-Fa-f]+)", external_id)
    if not ident or ident[3] != args["parm"][0]:
        return None
    payload = {"version": 1, "external_id": external_id, "source_url": url,
               "title": _norm(title), "classifier": _norm(classifier)}
    return {**payload, "sha256": hashlib.sha256(json.dumps(payload, sort_keys=True,
            ensure_ascii=False).encode("utf-8")).hexdigest()}


def verified_movable_exclusion(lot, raw: dict) -> bool:
    if (getattr(lot, "source_system", None) != "akosta.info"
            or getattr(lot, "detail_level", None) != "detail"
            or not isinstance(raw.get(PROOF), dict)
            or raw.get("cadastral_numbers")):
        return False
    expected = movable_receipt(external_id=lot.external_id,
        url=lot.lot_url or lot.source_url or "", title=lot.title or "",
        description=lot.description or "", classifier=str(raw.get("classifier") or ""),
        cadastral_number=lot.cadastral_number, address=lot.address, category=lot.category)
    return expected is not None and raw[PROOF] == expected
