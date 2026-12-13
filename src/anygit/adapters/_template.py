"""Copy this module to add a custom (tier c) format adapter.

Prefer a declarative TOML spec (tier a) or ``anygit new-adapter`` (tier b)
when the format is entities with an identity field. Use this template when
parse, render, or merge needs format-specific rules.

1. Copy ``_template.py`` to ``src/anygit/adapters/<format>.py``.
   The module name must not start with ``_``; underscore modules are not
   registered, which is why this template does not register itself.
2. Set ``id`` and ``extensions`` (include the leading dot).
3. Implement ``parse`` and ``render``. ``diff`` and ``merge`` already
   implement field-level three-way merge; override them only when the format
   needs an extra rule.
4. Keep the module-level ``ADAPTER`` instance.
5. Add fixtures and tests, then open a pull request.

``parse`` returns a document whose component key is the engineer's reference
designator. ``render`` must round-trip, and when ``original`` is provided it
should preserve bytes that are not part of the semantic fields.
"""

from __future__ import annotations

from anygit.adapter import Adapter, Document, FieldChange, MergeResult


class ExampleAdapter(Adapter):
    id = "example"
    extensions = (".example",)

    def parse(self, data: bytes) -> Document:
        raise NotImplementedError("parse the file into components")

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        raise NotImplementedError("render the document back to bytes")

    def diff(self, before: Document, after: Document) -> list[FieldChange]:
        return super().diff(before, after)

    def merge(
        self, base: Document, ours: Document, theirs: Document
    ) -> MergeResult:
        return super().merge(base, ours, theirs)


# Registered only after this file is copied to a public module name.
ADAPTER = ExampleAdapter()
