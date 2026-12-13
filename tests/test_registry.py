"""Registry discovery and the shared diff and merge rules."""

from __future__ import annotations

import pkgutil

from anygit.adapter import Adapter, Conflict, Document, FieldChange
from anygit.diffing import format_changes, format_document
from anygit.registry import discover


def test_template_module_exists_and_is_not_registered() -> None:
    import anygit.adapters as package
    import anygit.adapters._template as template
    from anygit.adapter import Adapter

    names = [module.name for module in pkgutil.iter_modules(package.__path__)]
    assert "_template" in names
    assert isinstance(template.ADAPTER, Adapter)
    assert template.ADAPTER.id == "example"

    registered = discover()
    assert all(
        type(adapter).__module__ != "anygit.adapters._template" for adapter in registered
    )
    assert all(
        not type(adapter).__module__.rsplit(".", 1)[-1].startswith("_")
        for adapter in registered
    )
    public = [
        module.name
        for module in pkgutil.iter_modules(package.__path__)
        if not module.name.startswith("_")
    ]
    # On the core branch the template is the only adapter module.
    if not public:
        assert registered == []


def test_format_changes_value_edit() -> None:
    changes = [
        FieldChange(key="R12", field="value", before="10k", after="4.7k"),
    ]
    assert format_changes(changes) == "R12 value 10k -> 4.7k\n"


def test_format_changes_sorts_and_covers_add_and_remove() -> None:
    changes = [
        FieldChange(key="R12", field="value", before="10k", after=None),
        FieldChange(key="C1", field="value", before=None, after="1u"),
        FieldChange(key="R12", field="footprint", before="A", after="B"),
    ]
    assert format_changes(changes) == (
        "C1 value added 1u\n"
        "R12 footprint A -> B\n"
        "R12 value removed 10k\n"
    )


def test_format_changes_empty() -> None:
    assert format_changes([]) == ""


def test_format_document_sorts_keys_and_fields() -> None:
    document = Document(
        format_id="kicad_sch",
        components={
            "R12": {
                "value": "10k",
                "tolerance": "1%",
                "footprint": "Resistor_SMD:R_0805_2012Metric",
            },
            "C1": {"value": "1u"},
        },
    )
    assert format_document(document) == (
        "C1 value=1u\n"
        "R12 footprint=Resistor_SMD:R_0805_2012Metric tolerance=1% value=10k\n"
    )


def _doc(components: dict[str, dict[str, str]]) -> Document:
    return Document(format_id="kicad_sch", components=components)


def test_diff_reports_value_change() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    before = _doc({"R12": {"value": "10k"}})
    after = _doc({"R12": {"value": "4.7k"}})
    assert format_changes(adapter.diff(before, after)) == "R12 value 10k -> 4.7k\n"


def test_clean_three_way_merge() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k", "footprint": "Old"}})
    ours = _doc({"R12": {"value": "4.7k", "footprint": "Old"}})
    theirs = _doc({"R12": {"value": "10k", "footprint": "New"}})
    result = adapter.merge(base, ours, theirs)
    assert result.conflicts == []
    assert result.document.components == {
        "R12": {"value": "4.7k", "footprint": "New"},
    }
    assert result.document.format_id == "kicad_sch"


def test_real_value_conflict_keeps_ours() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k"}})
    ours = _doc({"R12": {"value": "4.7k"}})
    theirs = _doc({"R12": {"value": "1k"}})
    result = adapter.merge(base, ours, theirs)
    assert result.conflicts == [
        Conflict(key="R12", field="value", base="10k", ours="4.7k", theirs="1k"),
    ]
    assert result.document.components["R12"]["value"] == "4.7k"


def test_same_change_on_both_sides_is_clean() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k"}})
    edited = _doc({"R12": {"value": "4.7k"}})
    result = adapter.merge(base, edited, edited)
    assert result.conflicts == []
    assert result.document.components == {"R12": {"value": "4.7k"}}


def test_component_added_on_one_side() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k"}})
    ours = _doc({"R12": {"value": "10k"}, "C1": {"value": "1u"}})
    theirs = _doc({"R12": {"value": "10k"}})
    result = adapter.merge(base, ours, theirs)
    assert result.conflicts == []
    assert result.document.components["C1"] == {"value": "1u"}


def test_identical_adds_collapse() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({})
    added = _doc({"R12": {"value": "10k"}})
    result = adapter.merge(base, added, added)
    assert result.conflicts == []
    assert result.document.components == {"R12": {"value": "10k"}}


def test_delete_unchanged_component() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k"}, "C1": {"value": "1u"}})
    ours = _doc({"C1": {"value": "1u"}})
    theirs = _doc({"R12": {"value": "10k"}, "C1": {"value": "1u"}})
    result = adapter.merge(base, ours, theirs)
    assert result.conflicts == []
    assert "R12" not in result.document.components
    assert result.document.components["C1"] == {"value": "1u"}


def test_delete_modified_component_conflicts_and_keeps_edit() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k", "footprint": "Old"}})
    ours = _doc({"R12": {"value": "4.7k", "footprint": "Old"}})
    theirs = _doc({})
    result = adapter.merge(base, ours, theirs)
    assert result.document.components == {
        "R12": {"value": "4.7k", "footprint": "Old"},
    }
    assert result.conflicts == [
        Conflict(key="R12", field="value", base="10k", ours="4.7k", theirs=None),
    ]


def test_conflicting_adds_keep_ours() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({})
    ours = _doc({"R12": {"value": "4.7k"}})
    theirs = _doc({"R12": {"value": "1k"}})
    result = adapter.merge(base, ours, theirs)
    assert result.document.components == {"R12": {"value": "4.7k"}}
    assert result.conflicts == [
        Conflict(key="R12", field="value", base=None, ours="4.7k", theirs="1k"),
    ]


def test_merge_does_not_mutate_inputs() -> None:
    adapter = Adapter()
    adapter.id = "kicad_sch"
    base = _doc({"R12": {"value": "10k"}})
    ours = _doc({"R12": {"value": "4.7k"}})
    theirs = _doc({"R12": {"value": "1k"}})
    adapter.merge(base, ours, theirs)
    assert ours.components["R12"]["value"] == "4.7k"
    assert theirs.components["R12"]["value"] == "1k"
    assert base.components["R12"]["value"] == "10k"
