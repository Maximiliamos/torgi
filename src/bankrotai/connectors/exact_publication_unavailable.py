"""Lot-level unavailability is not a source outage or a lifecycle observation."""


class ExactPublicationUnavailable(RuntimeError):
    """The exact URL returned explicit evidence it cannot serve this publication.

    This does not say why the record is unavailable or that the lot is closed.
    Do not use for access refusals, unknown redirects, or malformed detail.
    """

    def __init__(self, source_system: str, reason: str) -> None:
        self.source_system = source_system
        self.reason = reason
        super().__init__(f"{source_system}: exact publication unavailable ({reason})")
