"""Tier a/b adapters, external protocol, scaffolding, and conformance."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document, ParseSerializeAdapter
from anygit.cli import main
from anygit.conformance import check_adapter
from anygit.declarative import load_spec, load_yaml_subset
from anygit.diffing import format_changes, format_document
from anygit.registry import discover, load_spec as registry_load_spec, reset


def invoke(argv: list[str]) -> tuple[int, str, str]:
    import io
    from contextlib import redirect_stderr, redirect_stdout

    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            main(argv)
        except SystemExit as exc:
            code = 0 if exc.code is None else int(exc.code)
        else:
            code = 0
    return code, stdout.getvalue(), stderr.getvalue()


def _git(repo: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


_ROOT = Path(__file__).resolve().parents[1]
_PARTS = _ROOT / "examples" / "declarative" / "parts.toml"
_DEMO = _ROOT / "examples" / "declarative" / "demo.parts.json"


def test_registry_loads_declarative_example() -> None:
    adapter = registry_load_spec(_PARTS)
    assert adapter.tier == "a"
    assert adapter.id == "parts"
    assert adapter.extensions == (".parts.json",)
    document = adapter.parse(_DEMO.read_bytes())
    assert document.components == {"R12": {"value": "10k", "footprint": "0805"}}
    again = adapter.parse(adapter.render(document))
    assert again.components == document.components

    ours = adapter.parse(
        json.dumps(
            {"parts": [{"ref": "R12", "value": "4.7k", "footprint": "0805"}]}
        ).encode()
    )
    theirs = adapter.parse(
        json.dumps(
            {"parts": [{"ref": "R12", "value": "10k", "footprint": "1206"}]}
        ).encode()
    )
    changes = adapter.diff(document, ours)
    assert format_changes(changes) == "R12 value 10k -> 4.7k\n"
    merged = adapter.merge(document, ours, theirs)
    assert merged.conflicts == []
    assert merged.document.components["R12"] == {"value": "4.7k", "footprint": "1206"}
    conflicted = adapter.merge(
        document,
        ours,
        adapter.parse(
            json.dumps(
                {"parts": [{"ref": "R12", "value": "1k", "footprint": "0805"}]}
            ).encode()
        ),
    )
    assert conflicted.conflicts[0].base == "10k"
    assert conflicted.conflicts[0].ours == "4.7k"
    assert conflicted.conflicts[0].theirs == "1k"
    assert conflicted.document.components["R12"]["value"] == "4.7k"


def test_yaml_subset_matches_toml_spec() -> None:
    mapping = load_yaml_subset(
        "\n".join(
            [
                "id: parts",
                "globs:",
                '  - "*.parts.json"',
                "container: json",
                "entity: parts",
                "identity: ref",
                "highlight:",
                "  - value",
                "  - footprint",
            ]
        )
    )
    from anygit.declarative import spec_from_mapping

    spec = spec_from_mapping(mapping, origin="inline.yaml")
    assert spec.id == "parts"
    assert spec.highlight == ("value", "footprint")
    assert spec.extensions == (".parts.json",)


@pytest.mark.parametrize(
    ("container", "extension", "encode"),
    [
        ("xml", ".sheet.xml", None),
        ("ini", ".sheet.ini", None),
        ("zip-xml", ".sheet.zip", None),
    ],
)
def test_builtin_containers_round_trip(
    tmp_path: Path, container: str, extension: str, encode: None
) -> None:
    del encode
    spec_path = tmp_path / "spec.toml"
    spec_path.write_text(
        "\n".join(
            [
                'id = "sheet"',
                f'globs = ["*{extension}"]',
                f'container = "{container}"',
                'entity = "part"',
                'identity = "ref"',
                'highlight = ["value", "footprint"]',
                "",
            ]
        ),
        encoding="utf-8",
    )
    adapter = load_spec(spec_path)
    document = Document(
        format_id="sheet",
        components={"R12": {"value": "10k", "footprint": "0805"}},
    )
    rendered = adapter.render(document)
    if container == "zip-xml":
        with zipfile.ZipFile(__import__("io").BytesIO(rendered)) as archive:
            assert any(name.endswith(".xml") for name in archive.namelist())
    parsed = adapter.parse(rendered)
    assert parsed.components == document.components
    assert adapter.parse(adapter.render(parsed, original=rendered)).components == (
        document.components
    )


def test_parse_serialize_adapter_uses_core_merge() -> None:
    class LineAdapter(ParseSerializeAdapter):
        id = "line"
        extensions = (".line",)

        def parse(self, data: bytes) -> Document:
            text = data.decode("utf-8")
            components: dict[str, dict[str, str]] = {}
            for line in text.splitlines():
                if not line.strip():
                    continue
                key, rest = line.split(" ", 1)
                field, value = rest.split("=", 1)
                components[key] = {field: value}
            return Document(format_id=self.id, components=components)

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del original
            return format_document(document).encode("utf-8")

    adapter = LineAdapter()
    assert adapter.tier == "b"
    assert isinstance(adapter, Adapter)
    assert Adapter.tier == "c"
    base = adapter.parse(b"R12 value=10k\n")
    ours = adapter.parse(b"R12 value=4.7k\n")
    theirs = adapter.parse(b"R12 value=1k\n")
    result = adapter.merge(base, ours, theirs)
    assert result.document.components["R12"]["value"] == "4.7k"
    assert result.conflicts[0].theirs == "1k"
    assert adapter.render(result.document) == adapter.serialize(result.document)


def test_external_executable_protocol(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "widget_adapter.py"
    script.write_text(
        "\n".join(
            [
                "import base64, json, sys",
                "request = json.loads(sys.stdin.buffer.read().decode())",
                "op = request['op']",
                "def components_of(text):",
                "    components = {}",
                "    for line in text.splitlines():",
                "        if not line.strip():",
                "            continue",
                "        parts = line.split()",
                "        fields = {}",
                "        for part in parts[1:]:",
                "            name, value = part.split('=', 1)",
                "            fields[name] = value",
                "        components[parts[0]] = fields",
                "    return components",
                "def render(document):",
                "    lines = []",
                "    for key in sorted(document['components']):",
                "        fields = document['components'][key]",
                "        bits = [key] + [f'{name}={fields[name]}' for name in sorted(fields)]",
                "        lines.append(' '.join(bits))",
                "    text = '\\n'.join(lines)",
                "    if text:",
                "        text += '\\n'",
                "    return text.encode()",
                "if op == 'parse':",
                "    text = base64.b64decode(request['data_b64']).decode()",
                "    payload = {'ok': True, 'document': {'format_id': 'widget', 'components': components_of(text)}}",
                "elif op == 'render':",
                "    data = render(request['document'])",
                "    payload = {'ok': True, 'data_b64': base64.b64encode(data).decode()}",
                "else:",
                "    payload = {'ok': False, 'error': 'unsupported'}",
                "sys.stdout.write(json.dumps(payload))",
            ]
        ),
        encoding="utf-8",
    )
    command = f"{sys.executable} {script}"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "--local", "user.name", "Anygit CI")
    _git(repo, "config", "--local", "user.email", "anygit-ci@example.com")
    _git(repo, "config", "--local", "anygit.adapter.widget.command", command)
    _git(repo, "config", "--local", "anygit.adapter.widget.extensions", ".widget")
    monkeypatch.chdir(repo)
    reset()
    found = [adapter for adapter in discover() if adapter.id == "widget"]
    assert len(found) == 1
    adapter = found[0]
    document = adapter.parse(b"R12 value=10k\n")
    assert document.components == {"R12": {"value": "10k"}}
    assert adapter.render(document) == b"R12 value=10k\n"
    changed = adapter.parse(b"R12 value=4.7k\n")
    assert "R12 value 10k -> 4.7k" in __import__(
        "anygit.diffing", fromlist=["format_changes"]
    ).format_changes(adapter.diff(document, changed))


def test_entry_point_registers_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    class Widget(Adapter):
        id = "widget"
        extensions = (".widget",)

        def parse(self, data: bytes) -> Document:
            raise NotImplementedError

        def render(self, document: Document, original: bytes | None = None) -> bytes:
            raise NotImplementedError

    class Entry:
        name = "widget"

        @staticmethod
        def load() -> Widget:
            return Widget()

    def fake_entry_points(group: str | None = None):
        assert group == "anygit.adapters"
        return [Entry()]

    monkeypatch.setattr("importlib.metadata.entry_points", fake_entry_points)
    reset()
    assert any(adapter.id == "widget" for adapter in discover())


def test_package_toml_spec_is_discovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anygit.adapters as package

    spec = tmp_path / "parts.toml"
    spec.write_text(_PARTS.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(package, "__path__", [str(tmp_path)])
    reset()
    assert any(adapter.id == "parts" for adapter in discover())


def test_new_adapter_then_test_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapters = tmp_path / "src" / "anygit" / "adapters"
    adapters.mkdir(parents=True)
    (adapters / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    code, out, err = invoke(["new-adapter", "widget"])
    assert code == 0, err
    assert (adapters / "widget.py").is_file()
    assert (tmp_path / "tests" / "test_widget.py").is_file()
    assert (tmp_path / "tests" / "fixtures" / "widget" / "base.widget").is_file()
    provenance = (tmp_path / "tests" / "fixtures" / "PROVENANCE.md").read_text(
        encoding="utf-8"
    )
    assert "widget/base.widget" in provenance
    code, out, err = invoke(["test-adapter", "widget"])
    assert code == 0, err
    assert "conforms" in out
    code, _out, err = invoke(["new-adapter", "widget"])
    assert code == 2
    assert "already exists" in err
    code, _out, err = invoke(["new-adapter", "Bad-Name"])
    assert code == 2


def test_test_adapter_reports_conflict_failure(tmp_path: Path) -> None:
    class Broken(ParseSerializeAdapter):
        id = "broken"
        extensions = (".broken",)

        def parse(self, data: bytes) -> Document:
            return Document(format_id=self.id, components={"R12": {"value": "same"}})

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del document, original
            return b"R12 value=same\n"

    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    for stem in ("base", "ours", "theirs", "conflict_ours", "conflict_theirs"):
        (fixtures / f"{stem}.broken").write_text("R12 value=same\n", encoding="utf-8")
    failures = check_adapter(Broken(), fixtures)
    assert any("10k -> 4.7k" in failure for failure in failures)
