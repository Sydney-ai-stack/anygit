"""Adapter interface and the shared field-level diff and merge.

Adapters choose stable component keys, such as a UUID or a reference
designator. Three tiers share this module:

* Tier a, declarative: a TOML spec loaded by ``anygit.declarative``. Existing
  files support semantic diff and use the driver's text merge fallback.
* Tier b, minimal code: subclass :class:`ParseSerializeAdapter` and implement
  ``parse`` and ``serialize``. Diff, merge, textconv, and the merge driver
  come from core.
* Tier c, custom: subclass :class:`Adapter` and implement ``parse`` and
  ``render``, overriding ``diff`` or ``merge`` when the format needs its own
  rules. This class is that tier.

``diff`` and ``merge`` implement the phase-1 rules and can be overridden.
"""

from __future__ import annotations

from dataclasses import dataclass, field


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


class DuplicateKeyError(ValueError):
    """An ambiguous identity. The merge driver treats this as a conflict."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate key {key!r}")


@dataclass
class Document:
    format_id: str
    # Component identity -> field -> value.
    components: dict[str, dict[str, str]] = field(default_factory=dict)

    def add(self, key: str, fields: dict[str, str]) -> None:
        """Use while parsing so even identical repeated keys are detected."""
        if key in self.components:
            raise DuplicateKeyError(key)
        self.components[key] = fields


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
    # Set to False if the driver must never render a merged document.
    writes_merges = True
    id: str
    extensions: tuple[str, ...] = ()

    def parse(self, data: bytes) -> Document:
        raise NotImplementedError

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        raise NotImplementedError

    def identity_blocks(self, data: bytes) -> dict[str, bytes] | None:
        """Return each component's complete, exact source bytes, or opt out.

        Keys must match parse(data).components. Include unmodeled lines and
        sub-blocks, and raise ValueError for invalid or duplicate identities.
        The driver checks rendered and text-merged blocks independently.
        """
        return None

    def validate_merge(
        self, base: bytes, ours: bytes, theirs: bytes, merged: bytes, side: int | None
    ) -> bool:
        """Check source edits the projection and identity blocks cannot verify.

        All arguments are in their original file encodings. For a clean
        result side is None. For a conflict, merged is the result of choosing
        ours (0) or theirs (1) at each hunk, with other edits preserved.
        """
        return True

    def decode_text(self, data: bytes) -> str | None:
        """Decode a file in its own encoding, removing any encoding BOM.

        Return None to leave Git's byte-oriented text/binary handling in
        place. Override together with encode_text for other encodings.
        """
        return None

    def encode_text(self, text: str, like: bytes) -> bytes:
        """Encode merged text or markers using the conventions of 'like'.

        The driver passes the original ours file. Preserve its encoding,
        BOM and line endings, raising ValueError for unrepresentable text.
        """
        return text.encode("utf-8")

    def unmodeled_changes(self, base_bytes: bytes, side_bytes: bytes) -> bool:
        """Can changes from the base escape a field-level merge?

        Return True to request a three-way text merge. Override this when
        comparing format-specific source spans is more precise, or when
        render cannot safely apply some changes (such as new components).
        False means the modeled changes account for every byte that changed.
        """
        if base_bytes == side_bytes:
            return False
        side = self.parse(side_bytes)
        # A lossy renderer may happen to reproduce a deleted comment. With
        # no field changes, the entire byte difference is outside the model.
        base = self.parse(base_bytes) if base_bytes else Document(self.id)
        if side.components == base.components:
            return True
        try:
            return self.render(side, original=base_bytes) != side_bytes
        except (ValueError, NotImplementedError):
            return True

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
        sides setting different values conflict and the result document
        keeps ours. A component added on only one side is kept. A
        component deleted on one side and unchanged on the other is deleted.
        A component deleted on one side and modified on the other conflicts
        and the modified component is kept. Independent additions under the
        same key conflict unless their fields are identical.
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
        # Without a common component, combining even disjoint fields could
        # invent a part that neither side added.
        conflicts = [
            Conflict(key, field, None, ours.get(field), theirs.get(field))
            for field in sorted(ours.keys() | theirs.keys())
            if ours.get(field) != theirs.get(field)
        ]
        return dict(ours), conflicts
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
