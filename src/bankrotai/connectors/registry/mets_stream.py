"""Bounded extraction of one complete primary view from oversized M-ETS HTML."""
from __future__ import annotations

from html.parser import HTMLParser


class ExactMetsView(HTMLParser):
    """Retain one view at a time; recommendations under noindex are excluded."""

    def __init__(self, sku: str, limit: int, *, capture_class: str = "generalview-container",
                 require_single_sku: bool = False) -> None:
        super().__init__(convert_charrefs=False)
        self.sku = sku
        self.limit = limit
        self.capture_class = capture_class
        self.require_single_sku = require_single_sku
        self.sku_count = 0
        self.depth = 0
        self.noindex = 0
        self.start_depth: int | None = None
        self.parts: list[str] = []
        self.size = 0
        self.matches = 0
        self.invalid = False
        self.result: str | None = None
        self.saw_primary_view = False
        self.view_mark: tuple[int, int, int, int] | None = None

    @property
    def pending_exact_scope(self) -> bool:
        return (self.start_depth is not None and not self.invalid and self.matches == 1
                and (not self.require_single_sku or self.sku_count == 1))

    def _append(self, text: str) -> None:
        if self.start_depth is None or self.invalid:
            return
        self.size += len(text.encode("utf-8"))
        if self.size > self.limit:
            self.invalid = True
            self.parts.clear()
        else:
            self.parts.append(text)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "noindex":
            self.noindex += 1
        if tag == "div":
            self.depth += 1
            if self.capture_class in (values.get("class") or "").split():
                self.saw_primary_view = True
                if self.start_depth is not None:
                    self.invalid = True
                elif not self.noindex:
                    self.start_depth = self.depth
                    self.parts = []
                    self.size = self.matches = self.sku_count = 0
                    self.invalid = False
        # A multi-lot procedure can contain hundreds of unselected views.
        # Keep counting every SKU, but release complete SKU-less sibling views
        # before they crowd out the procedure disclosure. Never drop the target.
        if (tag == "div" and self.require_single_sku and self.start_depth is not None
                and "generalview-container" in (values.get("class") or "").split()):
            if self.view_mark is not None:
                self.invalid = True
            self.view_mark = self.depth, len(self.parts), self.size, self.sku_count
        self._append(self.get_starttag_text() or "")
        if values.get("itemprop") == "sku" and values.get("content") is not None:
            if self.start_depth is not None:
                self.sku_count += 1
                if values.get("content") == self.sku and not self.noindex:
                    self.matches += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in {"div", "noindex"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        self._append(f"</{tag}>")
        if tag == "div":
            if self.view_mark is not None and self.view_mark[0] == self.depth:
                _, offset, size, before = self.view_mark
                if before == self.sku_count and not self.invalid:
                    del self.parts[offset:]
                    self.size = size
                self.view_mark = None
            if self.start_depth == self.depth:
                if self.pending_exact_scope:
                    self.result = "".join(self.parts)
                self.start_depth = None
                self.parts = []
            self.depth = max(0, self.depth - 1)
        if tag == "noindex":
            self.noindex = max(0, self.noindex - 1)

    def handle_data(self, data):
        self._append(data)

    def handle_entityref(self, name):
        self._append(f"&{name};")

    def handle_charref(self, name):
        self._append(f"&#{name};")

    def handle_comment(self, data):
        self._append(f"<!--{data}-->")
