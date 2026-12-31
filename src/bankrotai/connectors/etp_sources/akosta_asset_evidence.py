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
    r"традиционная|двухъящичная|консольный|книжный|темно-коричневый"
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
    r"|обеденный стул [a-z]{2,24} [a-z]{2,24} и современный обеденный стул [a-z]{2,24}"
    r"|настольная лампа в стиле рустик|керамическая настольная лампа"
    r"|традиционный буфет-витрина в георгианском стиле из коллекции [a-z]{2,24}"
    r" от американского бренда [a-z]{2,24}(?: [a-z]{2,24}){0,3}"
    r"|темно-коричневая деревянная консоль или приставной столик с выдвижными ящиками и открытыми полками"
    r"|классическое кресло выделяется элегантной утяжкой пуговицами на высокой спинке"
    r"|изголовье кровати"
    r"|бежевый пуфик из мягкой кожи на низких резных ножках"
    r"|деревянная односпальная кровать с матрасом в ромбовидную стежку и прикроватной тумбой"
    r"|вертикальная морозильная камера [a-z]{2,24} \(высота \d{2,3} см\., ширина \d{2,3}(?:,\d)? см\.\)"
    r"|декоративная этническая скульптура [a-z]{2,24} \(испанский бренд [a-z]{2,24}\)"
    r" высотой \d{2,3} см\., шириной \d{2,3} см\., глубиной \d{2,3},? см\."
    r"|традиционное китайское кресло \(2 штуки\) со столиком, изготовленные из твердых пород дерева"
    r"|диван икеа эктроп со съемным чехлом|кресло икеа эктроп"
    r"|стул ikea [a-z]{2,24} \([1-9] штуки\)|настольная лампа"
    r"|письменный стол [a-z]{2,24} от фабрики [a-z]{2,24} [a-z]{2,24},"
    r" выполненный в современном стиле с элементами ар-деко"
    r"|high-end аппаратура, которая внешне и по конструктивным особенностям напоминает модель [a-z]{2,24} [a-z]{2,6}-\d{1,4}"
    r"|темно-серая тумба или низкий столик с двумя открытыми полками в стиле мебели ikea"
    r"|напольная акустическая система, которая внешне похожа на модель [a-z]{2,24} [a-z]{2,24} [a-z]{2,24} французского производителя"
    r"|классический напольный торшер с темной точеной деревянной стойкой и светлым коническим абажуром"
    r"|точеный подсвечник классической формы"
    r"|консоль [a-z]{2,24} от бренда [a-z]{2,24} [a-z]{2,24}"
    r"|классическое винтажное кресло в стиле людовика xv с мягкой обивкой и резными деревянными ножками \(2 штуки\)"
    r"|традиционная двухъящичная тумба \(прикроватный столик\) из коллекции [a-z]{2,24} [a-z]{2,24}"
    r" от американского бренда [a-z]{2,24} [a-z]{2,24}"
    r"|классическое кресло в стиле людовика xv с резным белым деревянным каркасом и коричневой шелковистой обивкой"
    r"|классический деревянный комод из массива дерева с множеством выдвижных ящиков и резными ручками"
    r"|настольная лампа с квадратным деревянным основанием и белым тканевым абажуром"
    r"|стул, дизайн которого внешне напоминает модель [a-z]{2,24} \d{1,2} от итальянского производителя [a-z]{2,24} \d{4}"
    r"|двухдверный шкаф-купе с белыми или кремовыми фасадами в лаконичной темной рамке \(профиле\)\.?"
    r"|большой деревянный шкаф-купе с раздвижными дверями и текстурой под натуральное дерево \(орех или гикори\)"
    r"|декоративный фонарь или подвесной светильник из бамбука, созданный на основе винтажной рыболовной ловушки \(3 штуки\)"
    r"|классическое кресло с высокой спинкой и мягкой подушкой в красно-терракотовой гамме"
    r"|профессиональный саммит-тренажер \(климбер-эллипсоид\) модели [a-z]{2,24} [a-z]{2,24} [a-z0-9]{2,16} [a-z]{2,24} [a-z]{2,24}"
    r"|беговая дорожка модели [a-z]{2,24} [a-z]{2,24} [a-z0-9]{2,16} с фирменной системой амортизации бегового полотна [a-z]{2,24}"
    r"|односпальная кровать с мягким коричневым изголовьем и ярким узорчатым покрывалом"
    r"|деревянный открытый стеллаж, похожий на популярные модели мебели для хранения от ikea"
    r"|деревянный стеллаж-этажерка из натурального дерева с реечными полками, похожий на универсальные модели для хранения"
    r"|пуф-глайдер с маятниковым механизмом качения \(например, модель [a-z]{2,24} [a-z]{2,24}"
    r" или аналогичный пуф фабрики [a-z]{2,24}\)"
    r"|классическое кресло в традиционную красно-синюю шотландскую клетку \(tartan\) с мягкими округлыми подлокотниками"
    r"|боевой щит народа даяков с острова борнео \(индонезия/малайзия\), известный как клиау \(kliau\) или терабаи"
    r"|журнальный столик с насыщенным красно-коричневым оттенком дерева"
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
