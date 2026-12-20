"""Read procedure and lot references from the original provider payloads."""
import re


def procedure(source, raw):
    system = source.source_system
    if system == "torgi-russia.ru":
        for name, pattern in (
            ("cdtrf", r"https://torgi\.cdtrf\.ru/trades/(\d+)/?"),
            ("mets", r"https://m-ets\.ru/(\d+)/?"),
            ("sber", r"https://utp\.sberbank-ast\.ru/Bankruptcy/NBT/PurchaseView/[78]/0/0/(\d+)/?"),
        ):
            match = re.fullmatch(pattern, source.etp_url or "")
            if match:
                return f"{name}:{match[1]}", None
    if system == "cdtrf.ru":
        trade = str(raw.get("trade_id"))
        if trade.isdecimal() and source.source_url == f"https://torgi.cdtrf.ru/trades/{trade}":
            return f"cdtrf:{trade}", None
    if system == "m-ets.ru":
        match = re.fullmatch(r"(\d+)-([1-9]\d*)", source.external_id or "")
        if match and str(raw.get("lot_number")) == match[2]:
            return f"mets:{match[1]}", match[2]
    if system == "fedresurs.ru":
        bidding, lot = raw.get("bidding"), raw.get("lot")
        if not isinstance(bidding, dict) or not isinstance(lot, dict):
            return None, None
        place = bidding.get("tradePlace")
        number = str(lot.get("number"))
        if (not isinstance(place, dict) or not re.fullmatch("[1-9][0-9]*", number)
                or not (source.external_id or "").endswith(":" + number)
                or str(raw.get("lot_number")) != number):
            return None, None
        for title, name, pattern in (
            ("Центр дистанционных торгов", "cdtrf", r"(\d+)"),
            ("Межрегиональная Электронная Торговая Система", "mets", rf"(\d+)-МЭТС-{number}"),
            ("Электронная площадка Центра реализации", "centerr", rf"ПП-(\d+)/{number}"),
            ('"АРБбитЛот"', "arbbitlot", r"ПП-(\d+)"),
        ):
            match = re.fullmatch(pattern, str(bidding.get("number")))
            if place.get("name") == title and match:
                return f"{name}:{match[1]}", number
    if raw.get("individual_lot_identity_verified") is True:
        for host, name, key in (
            ("sberbank-ast.ru", "sber", "source_purchase_id"),
            ("centerr.ru", "centerr", "trade_id"),
            ("arbbitlot.ru", "arbbitlot", "procedure_id"),
        ):
            value = str(raw.get(key))
            if system == host and re.fullmatch(r"0*[1-9]\d*", value):
                number = str(raw.get("lot_number"))
                return f"{name}:{value.lstrip('0')}", number if number.isdecimal() else None
    return None, None
