"""Fedresurs registry boundary: opt-in offline browser candidate, never a fallback.

The browser DOM is not yet a certified production catalogue. Even an explicit
candidate selection cannot authorize a network request or return ingestible
lots. The normal JSON connector is unchanged when this mode is not selected.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from bankrotai.connectors.base import AuctionConnector, ConnectorHealth, ConnectorPage
from bankrotai.connectors.registry.fedresurs_browser_production import (
    parse_production_card,
    parse_production_listing,
)
from bankrotai.connectors.registry.fedresurs_public import TRANSPORT_ENV, FedresursBiddingsConnector, FedresursPublicError

_CANDIDATE = "browser_candidate"
_BLOCKED = (
    "Fedresurs browser access_limited: production browser not certified "
    "(operator permission, native filter/pagination and durable quota evidence required)"
)


class FedresursBrowserCandidateConnector(AuctionConnector):
    """Production interface for a blocked transport and explicit offline replay.

    Do not call the JSON connector from this class, even after a refusal.
    Candidate evidence is intentionally isolated from the normal source identity
    and cannot establish an end-of-catalogue receipt.
    """

    source_id = "fedresurs.ru"
    capabilities = frozenset({"search"})
    safe_for_reconciliation = False

    async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
        raise FedresursPublicError(_BLOCKED)

    async def fetch_lot(self, external_id: str):
        raise FedresursPublicError(_BLOCKED)

    async def healthcheck(self) -> ConnectorHealth:
        return ConnectorHealth(
            status="blocked",
            message=_BLOCKED,
            metadata={"transport": _CANDIDATE, "production_enabled": False, "network_access": False},
        )

    def inspect_saved_dom(
        self, *, listing_url: str, listing_html: str, cards: Mapping[str, str]
    ) -> ConnectorPage:
        """Normalize sanitized, externally supplied native DOM offline only.

        Require one exact card for every *observed* procedure, without implying
        that all selected procedures or all nested lots have been found. Do not
        accept a caller-supplied end flag, status, identity or count as proof.
        """
        listing = parse_production_listing(listing_url, listing_html)
        expected = {f"https://fedresurs.ru/biddings/{guid}" for guid in listing["procedures"]}
        if set(cards) != expected:
            raise FedresursPublicError("Incomplete or unexpected offline procedure-card set")
        items = []
        identities: set[str] = set()
        for url in sorted(expected):
            page = parse_production_card(
                listing_url=listing_url, listing_html=listing_html, card_url=url, card_html=cards[url]
            )
            for item in page.items:
                if item.external_id in identities:
                    raise FedresursPublicError("Duplicate offline individual lot identity")
                identities.add(item.external_id)
                items.append(item)
        return ConnectorPage(items, metadata={
            "transport": _CANDIDATE, "candidate_only": True, "production_enabled": False,
            "observed_procedures": len(expected), "observed_individual_lots": len(items),
            "observed_cards_reconciled": True, "filter_selected_proven": False,
            "native_lot_total_proven": False, "catalogue_end_reached": False,
            "catalogue_walk_complete": False, "complete_source_inventory": False,
            "archival_enabled": False,
        })


def create_fedresurs_connector() -> AuctionConnector:
    mode = os.environ.get(TRANSPORT_ENV, "public")
    if mode == "public":
        return FedresursBiddingsConnector()
    if mode == _CANDIDATE:
        return FedresursBrowserCandidateConnector()
    # A typo in an explicitly configured browser mode must not silently fall
    # back to public JSON or accidentally resume an unauthorized source.
    raise FedresursPublicError("Unknown Fedresurs transport; stopped")