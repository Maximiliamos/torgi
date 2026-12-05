"""Asset location evidence shared by Fedresurs search and persistence."""
from __future__ import annotations

import re

from bankrotai.domain import NormalizedLot
from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text


def asset_region_codes(lot: NormalizedLot) -> set[str]:
    numbers = lot.raw_data.get("cadastral_numbers") or ([lot.cadastral_number] if lot.cadastral_number else [])
    codes = {code for number in numbers if (code := region_code_from_cadastral_number(number))}
    if codes:
        return codes
    # References to a court, organizer or viewing office are not asset location.
    primary = re.split(r"ознакомлени|организатор торгов|арбитражн\w* суд|контактн|по предварительной записи", lot.description, maxsplit=1, flags=re.I)[0]
    address = lot.address if lot.address and lot.address.casefold() in primary.casefold() else ""
    code = region_code_from_text(address or primary[:700])
    return {code} if code else set()

