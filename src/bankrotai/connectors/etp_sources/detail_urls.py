"""Derive public detail paths from provider-specific lot identifiers."""
import re


def detail_path(profile, external_id: str) -> str:
    from bankrotai.connectors.etp_sources.common import SourceAccessError, SourceSchemaError

    template = profile.detail_url_template
    if not template:
        raise SourceAccessError(f"{profile.source_id}: detail URL template is not proven")
    identity = external_id.removeprefix(profile.source_id + ":")
    if profile.source_id == "sistematorg.com":
        identity = identity.split(":", 1)[0]
        if not identity.isdigit():
            raise SourceSchemaError("sistematorg.com: invalid procedure identity")
    identity_path = identity
    if profile.source_id == "roseltorg.ru":
        code, sep, number = identity.rpartition("-")
        if not sep or not re.fullmatch(r"[a-zA-Z0-9._-]+", code) or code in {".", ".."} or not number.isdigit():
            raise SourceSchemaError("Invalid Roseltorg lot identity")
        identity_path = f"{code}/{number}"
    elif profile.detail_id_separator:
        identity_path = identity.replace("-", profile.detail_id_separator)
    sale_type, separator, lot_id = identity.rpartition("-")
    profit_parts = identity.split("-") if profile.source_id == "etp-profit.ru" else []
    if profile.source_id == "etp-profit.ru" and (
        len(profit_parts) != 3
        or profit_parts[0] not in {"oaof", "otpp"}
        or not all(part.isdigit() for part in profit_parts[1:])
    ):
        raise SourceSchemaError("etp-profit.ru: invalid kind/trade/lot identity")
    detail_url = template.format(
        identity=identity,
        identity_path=identity_path,
        sale_type=sale_type if separator else "",
        lot_id=lot_id if separator else identity,
        profit_kind=profit_parts[0] if profit_parts else "",
        profit_trade_id=profit_parts[1] if profit_parts else "",
        profit_lot_id=profit_parts[2] if profit_parts else "",
    )
    return detail_url
