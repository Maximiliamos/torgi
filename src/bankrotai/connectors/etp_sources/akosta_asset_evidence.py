"""Narrow, source-proven movable objects in Akosta's generic Other category."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit


def _norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


# Native catalogue 8925-ОАОФ (96 unique active rows) contains furniture,
# equipment, art and ambiguous objects. Do not classify by notice or keyword.
# A closed noun-phrase grammar only recognizes unequivocal furniture objects;
# any other wording remains reviewable. All words below are bounded furniture
# names, attributes, materials and parts, not arbitrary free-text suffixes.
_HEAD_MODIFIERS = (
    r"деревянн(?:ый|ая|ое)|классическ(?:ий|ая|ое)|кожан(?:ый|ая|ое)|"
    r"приставной|компактная|прикроватная|журнальный|обеденный|"
    r"массивный|прямоугольный|двуспальная|односпальная|"
    r"большой|распашной|двухдверный|белый|открытый|"
    r"винтажное|мягкий|угловой|современный|просторный|"
    r"традиционная|двухъящичная|консольный|книжный"
)
_HEAD = r"столик|тумба|диван|стол|кровать|кресло|комод|шкаф(?:-купе|-пенал)?|стул|стеллаж"
_MATERIAL = r"(?:светлого |натурального )?дерева|массива дерева"
_PART_MODIFIER = (
    r"выдвижными|толстыми|квадратными|резными|деревянными|"
    r"мягкими|закругленными|лаконичными|круглыми|"
    r"мягким|высоким|коричневым|светлым|"
    r"темной|характерной|каретной"
)
_PART = (
    r"ящиками|ножками|ручками|подлокотниками|"
    r"изголовьем|каркасом|текстурой|стяжкой(?: \(капитоне\))?"
)
_PART_PHRASE = rf"(?:тремя )?(?:(?:{_PART_MODIFIER}) ){{0,3}}(?:{_PART})"
_FURNITURE = re.compile(
    rf"(?:(?:{_HEAD_MODIFIERS}) ){{0,4}}(?:{_HEAD})"
    rf"(?: из (?:{_MATERIAL}))?"
    r"(?: в стиле честерфилд| в традиционном китайском стиле)?"
    rf"(?: с {_PART_PHRASE}(?: и {_PART_PHRASE}){{0,2}})?"
)

# Native reviewed cards include specific bounded model, style and accessory
# phrases. Keep full-match semantics: generic words or a notice number alone
# are not proof and an unrestricted description suffix is never accepted.
_STANDALONE_OBJECT = re.compile(
    r"(?:классическое )?полукресло в стиле людовика xvi(?: \([1-9] штуки\))?"
    r"|прикроватная (?:тумба|тумбочка) [a-z]{2,24} от "
    r"(?:фабрики|итальянского бренда) [a-z]{2,24}"
    r"|зеркальный телескоп, который похож на модель [a-z]{2,24} [a-z]{2,24}"
    r"|большой металлический гонг на специальной подставке"
    r"|деревянный журнальный столик темно-коричневого цвета с нижней полкой для хранения"
    r"|прикроватная тумба в современном стиле с выдвижным ящиком и нижней полкой"
    r"|двухкамерный холодильник из нержавеющей стали с вертикальными ручками-толкателями"
    r"|премиальная стойка для hi-fi"
    r"|приставной столик в стиле китайского чиппендейла или шинуазри"
)

PROOF = "akosta_exact_movable_exclusion_v1"


def movable_receipt(*, external_id: str, url: str, title: str, description: str,
                    classifier: str, cadastral_number: str | None, address: str | None,
                    category: str) -> dict | None:
    """Only exact native single-furniture statements with bounded wording."""
    if (category != "other" or cadastral_number or address
            or _norm(classifier) != "банкротство / прочее"
            or _norm(title) != _norm(description)
            or not (_FURNITURE.fullmatch(_norm(title)) or _STANDALONE_OBJECT.fullmatch(_norm(title)))):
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
