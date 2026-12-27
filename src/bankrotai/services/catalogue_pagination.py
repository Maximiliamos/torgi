"""Evidence vocabulary and a per-walk guard for fully repeated catalogue pages."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Hashable, Iterable


class RepeatedCataloguePage(RuntimeError):
    """Two distinct offsets returned the same complete page."""


@dataclass
class CataloguePageSignatures:
    label: str
    _scopes: dict[Hashable, dict[Hashable, int]] = field(default_factory=dict)
    _identities: dict[Hashable, dict[Hashable, int]] = field(default_factory=dict)

    def reset(self) -> None:
        self._scopes.clear()
        self._identities.clear()

    def unique_count(self, scope: Hashable) -> int:
        """Count independently observed identities within the selected scope."""
        return len(self._identities.get(scope, {}))

    def observe(
        self, scope: Hashable, page: int, signature: Hashable | None,
        identities: Iterable[Hashable] = (),
    ) -> bool:
        """A full replay is fatal; a partial overlap invalidates coverage proof."""
        rows = self._scopes.setdefault(scope, {})
        identity_pages = self._identities.setdefault(scope, {})
        if page == 1:
            rows.clear()
            identity_pages.clear()
        if signature:
            previous = rows.setdefault(signature, page)
            if previous != page:
                raise RepeatedCataloguePage(f"{self.label} repeated catalogue page; page={page} previous={previous}")
        overlap = False
        for identity in identities:
            if identity_pages.setdefault(identity, page) != page:
                overlap = True
        return overlap
