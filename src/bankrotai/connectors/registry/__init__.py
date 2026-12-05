from __future__ import annotations

from collections.abc import Callable
from functools import partial

from bankrotai.connectors.base import AuctionConnector


class ConnectorRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], AuctionConnector]] = {}

    def register(self, source_id: str, factory: Callable[[], AuctionConnector]) -> None:
        key = source_id.strip().lower()
        if not key:
            raise ValueError("source_id is required")
        if key in self._factories:
            raise ValueError(f"Connector already registered: {key}")
        self._factories[key] = factory

    def create(self, source_id: str) -> AuctionConnector:
        key = source_id.strip().lower()
        try:
            return self._factories[key]()
        except KeyError as exc:
            raise KeyError(f"Unknown connector: {source_id}") from exc

    def source_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))


connector_registry = ConnectorRegistry()


def _register_builtins() -> None:
    from bankrotai.connectors.registry.bidexpert import BidExpertConnector
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
    from bankrotai.connectors.registry.lot_online import LotOnlineConnector
    from bankrotai.connectors.registry.mets_public import MetsConnector
    from bankrotai.connectors.registry.direct_etp_pilots import DirectEtpPilotConnector, PILOT_SOURCE_IDS
    from bankrotai.connectors.registry.tbankrot import TBankrotConnector
    from bankrotai.connectors.registry.torgi_gov import TorgiGovConnector
    from bankrotai.connectors.registry.torgi_russia import TorgiRussiaConnector
    from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES

    connector_registry.register(TorgiGovConnector.source_id, TorgiGovConnector)
    connector_registry.register(TBankrotConnector.source_id, TBankrotConnector)
    connector_registry.register(FedresursBiddingsConnector.source_id, FedresursBiddingsConnector)
    connector_registry.register(LotOnlineConnector.source_id, LotOnlineConnector)
    # Explicit per-lot canary only; M-ETS is not a default full-sync source.
    connector_registry.register(MetsConnector.source_id, MetsConnector)
    # Preserve source-specific contracts that are more mature than the shared
    # captured-page adapters. Other pilots are upgraded to the new parsers below.
    preserved_pilots = {"cdtrf.ru", "rts-tender.ru"}
    for source_id in PILOT_SOURCE_IDS:
        if source_id in preserved_pilots:
            connector_registry.register(source_id, partial(DirectEtpPilotConnector, source_id))
    connector_registry.register(TorgiRussiaConnector.source_id, TorgiRussiaConnector)
    connector_registry.register(BidExpertConnector.source_id, BidExpertConnector)
    for source_id, connector_cls in SOURCE_CONNECTOR_TYPES.items():
        if source_id not in connector_registry.source_ids():
            connector_registry.register(source_id, connector_cls)


_register_builtins()

__all__ = ["ConnectorRegistry", "connector_registry"]
