"""Adapter interface and the shared field-level diff and merge.

Identity is the engineer's reference designator (the component key), not a
tool UUID. Three tiers share this module:

* Tier a, declarative: a TOML spec loaded by ``anygit.declarative``. The
  generic engines parse and render. Diff and merge come from :class:`Adapter`.
* Tier b, minimal code: subclass :class:`ParseSerializeAdapter` and implement
  ``parse`` and ``serialize``. Diff, merge, textconv, and the merge driver
  come from core.
* Tier c, custom: subclass :class:`Adapter` and implement ``parse`` and
  ``render``, overriding ``diff`` or ``merge`` when the format needs its own
  rules. This class is that tier.

``diff`` and ``merge`` implement the phase-1 rules and can be overridden.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldChange:
    key: str
    field: str
    before: str | None
    after: str | None


@dataclass(frozen=True)
class Conflict:
    key: str
    field: str
    base: str | None
    ours: str | None
    theirs: str | None


@dataclass
class Document:
    format_id: str
    # key -> field -> value. key is the engineer's name (reference designator).
    components: dict[str, dict[str, str]]


@dataclass
class MergeResult:
    document: Document
    conflicts: list[Conflict]


class Adapter:
    """Tier c: a format adapter with its own parse, render, and merge rules.

    Subclasses set ``id`` and ``extensions`` (leading dot included, for
    example ``(\".kicad_sch\",)``) and implement ``parse`` and ``render``.
    ``diff`` and ``merge`` already implement field-level three-way merge.
    """

    tier = "c"
    id: str
    extensions: tuple[str, ...] = ()

    def parse(self, data: bytes) -> Document:
        raise NotImplementedError

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        raise NotImplementedError

    def diff(self, before: Document, after: Document) -> list[FieldChange]:
        """Field changes between two documents, sorted by ``(key, field)``."""
        changes: list[FieldChange] = []
        keys = set(before.components) | set(after.components)
        for key in sorted(keys):
            left = before.components.get(key, {})
            right = after.components.get(key, {})
            fields = set(left) | set(right)
            for field in sorted(fields):
                old = left.get(field)
                new = right.get(field)
                if old != new:
                    changes.append(
                        FieldChange(key=key, field=field, before=old, after=new)
                    )
        return changes

    def merge(
        self, base: Document, ours: Document, theirs: Document
    ) -> MergeResult:
        """Field-level three-way merge.

        Unchanged fields and single-side edits are taken from the edited
        side. Both sides setting the same new value keeps that value. Both
        sides setting different values conflict and the rendered document
        keeps ours. A component that exists on only one side is kept. A
        component deleted on one side and unchanged on the other is deleted.
        A component deleted on one side and modified on the other conflicts
        and the modified component is kept. Identical adds collapse to one
        copy.
        """
        conflicts: list[Conflict] = []
        components: dict[str, dict[str, str]] = {}
        keys = set(base.components) | set(ours.components) | set(theirs.components)
        for key in sorted(keys):
            merged, found = _merge_component(
                key,
                base.components[key] if key in base.components else None,
                ours.components[key] if key in ours.components else None,
                theirs.components[key] if key in theirs.components else None,
            )
            conflicts.extend(found)
            if merged is not None:
                components[key] = merged
        conflicts.sort(key=lambda item: (item.key, item.field))
        return MergeResult(
            document=Document(format_id=self.id, components=components),
            conflicts=conflicts,
        )


def _merge_component(
    key: str,
    base: dict[str, str] | None,
    ours: dict[str, str] | None,
    theirs: dict[str, str] | None,
) -> tuple[dict[str, str] | None, list[Conflict]]:
    if ours is not None and theirs is not None and base is None:
        if ours == theirs:
            return dict(ours), []
        return _merge_fields(key, {}, ours, theirs)
    if base is None and ours is not None and theirs is None:
        return dict(ours), []
    if base is None and theirs is not None and ours is None:
        return dict(theirs), []
    if ours is None and theirs is None:
        return None, []
    if ours is None and theirs is not None:
        assert base is not None
        if theirs == base:
            return None, []
        return dict(theirs), _delete_conflicts(
            key, base, theirs, deleted_side="ours"
        )
    if theirs is None and ours is not None:
        assert base is not None
        if ours == base:
            return None, []
        return dict(ours), _delete_conflicts(
            key, base, ours, deleted_side="theirs"
        )
    assert base is not None and ours is not None and theirs is not None
    return _merge_fields(key, base, ours, theirs)


def _merge_fields(
    key: str,
    base: dict[str, str],
    ours: dict[str, str],
    theirs: dict[str, str],
) -> tuple[dict[str, str], list[Conflict]]:
    merged: dict[str, str] = {}
    conflicts: list[Conflict] = []
    fields = set(base) | set(ours) | set(theirs)
    for field in sorted(fields):
        before = base.get(field)
        our_value = ours.get(field)
        their_value = theirs.get(field)
        if our_value == their_value:
            if our_value is not None:
                merged[field] = our_value
            continue
        if our_value == before:
            if their_value is not None:
                merged[field] = their_value
            continue
        if their_value == before:
            if our_value is not None:
                merged[field] = our_value
            continue
        conflicts.append(
            Conflict(
                key=key,
                field=field,
                base=before,
                ours=our_value,
                theirs=their_value,
            )
        )
        if our_value is not None:
            merged[field] = our_value
    return merged, conflicts


def _delete_conflicts(
    key: str,
    base: dict[str, str],
    modified: dict[str, str],
    *,
    deleted_side: str,
) -> list[Conflict]:
    """Conflicts for a component removed on one side and edited on the other.

    ``deleted_side`` is ``\"ours\"`` or ``\"theirs\"``. Only fields that differ
    from base are reported. The deleted side's value is ``None``.
    """
    conflicts: list[Conflict] = []
    fields = set(base) | set(modified)
    for field in sorted(fields):
        before = base.get(field)
        edited = modified.get(field)
        if before == edited:
            continue
        if deleted_side == "theirs":
            conflicts.append(
                Conflict(key=key, field=field, base=before, ours=edited, theirs=None)
            )
        else:
            conflicts.append(
                Conflict(key=key, field=field, base=before, ours=None, theirs=edited)
            )
    return conflicts


class ParseSerializeAdapter(Adapter):
    """Tier b: implement ``parse`` and ``serialize`` only.

    ``render`` calls ``serialize``. Diff, merge, conflict reporting, textconv,
    and the merge driver are the tier-c implementations on :class:`Adapter`.
    """

    tier = "b"

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        raise NotImplementedError

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return self.serialize(document, original)
