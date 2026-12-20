"""BidExpert transaction evidence shared by listings, exact cards and map publication."""
import re


def lease_subject(text: str) -> bool:
    """Only the offered right, never the provider's mixed trade category."""
    text = " ".join(text.split()).casefold()
    if "аренд" not in text:
        return False
    # Older projections include the catalogue heading, deadline and section.
    text = re.sub(r"^лот №\s*\d+ .{0,180}?подача заявок до:.{0,90}?(?:недвижимость|земельные участки)\s+", "", text)
    if re.search(
        r"^(?:лот\s*№?\s*\d+\s*[-.:–]?\s*)?(?:аренда|субаренда|право аренды|"
        r"(?:продажа|выкуп|предоставление) права аренды|заключение договора аренды|объект аренды|в аренду|к аренде предлага\w*)\b"
        r"|\bправо (?:на )?заключения договора (?:суб)?аренды\b"
        r"|\bвыставля\w* на право аренды\b", text,
    ):
        return True
    if re.search(r"\b(?:продаж[аиу]|прода[её]тся|в собственность|передан\w* в аренду|сдан\w* в аренду)\b", text):
        return False
    return bool(re.search(
        r"\b(?:предоставить|предоставляется|предлагается) в аренду\b"
        r"|\bпредоставлени\w*[^;]{0,120}\bв аренду\b"
        r"|(?:^|[,;:–—-])\s*в аренду сроком на\b"
        r"|(?:^|[.;,:])\s*срок (?:договора )?аренды\s*[:–—-]?\s*\d+\s*(?:лет|год|месяц|дн)"
        r"|\bв аренду с разрешенным использованием\b"
        r"|\bобъектом аренды является\b"
        r"|\b(?:ежегодная|годовая|ежемесячная) арендная плата за\b"
        r"|\bначальная (?:цена|сумма) арендной платы\b"
        r"|\bвид права\s*[:–—-]\s*аренда сроком на\b"
        r"|\b(?:размер|предмет аукциона)[^.]{0,160}\bарендн\w* плат"
        r"|\bаукцион\w*[^.]{0,160}\bпо \(аренде\)", text,
    ))


def lease_offer(title: str, description: str) -> bool:
    """A primary sale heading takes precedence over tenant terms in the body."""
    if lease_subject(title):
        return True
    if re.search(r"\b(?:продажа|реализация|прода[её]тся|в собственность)\b", title, re.I):
        return False
    return lease_subject(description)
