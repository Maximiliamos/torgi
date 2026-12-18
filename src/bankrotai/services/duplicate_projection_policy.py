"""A shared property alone does not prove two publications are one sale."""
import hashlib
import json

from bankrotai.logic import _processed_lot_cadastral_numbers, _published_sale_url, _same_processed_cross_source_lot
from bankrotai.services.mets_identity_aliases import same_mets_alias_identity


def valid_duplicate_target(lot, parent) -> bool:
    return bool(parent is not None and parent.id != lot.id and parent.duplicate_of_id is None
                and (_same_processed_cross_source_lot(lot, parent) or same_mets_alias_identity(lot, parent)))



def sale_projection_key(lot) -> str | None:
    """Same sale evidence as ingestion, represented without copying any URL."""
    url = _published_sale_url(lot)
    assets = sorted(_processed_lot_cadastral_numbers(lot))
    if not url or not assets:
        return None
    payload = json.dumps(("same-sale-v1", url, assets), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
