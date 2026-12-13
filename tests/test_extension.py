"""Tier a/b adapters, external protocol, scaffolding, and conformance."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document, ParseSerializeAdapter
from anygit.external import ExternalAdapter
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


@pytest.fixture
def external_widget(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> ExternalAdapter:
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
                "    payload = {'version': 1, 'ok': True, 'document': {'format_id': 'widget-v1', 'components': components_of(text)}}",
                "elif op == 'render':",
                "    data = render(request['document'])",
                "    payload = {'version': 1, 'ok': True, 'data_b64': base64.b64encode(data).decode()}",
                "else:",
                "    payload = {'version': 1, 'ok': False, 'error': 'unsupported'}",
                "sys.stdout.write(json.dumps(payload))",
            ]
        ),
        encoding="utf-8",
    )
    command = f"{sys.executable} {script}"
    _git(git_repo, "config", "--local", "anygit.adapter.widget.command", command)
    _git(git_repo, "config", "--local", "anygit.adapter.widget.extensions", ".widget")
    monkeypatch.chdir(git_repo)
    reset()
    found = [adapter for adapter in discover() if adapter.id == "widget"]
    assert len(found) == 1
    assert isinstance(found[0], ExternalAdapter)
    return found[0]


def test_external_executable_protocol(external_widget: ExternalAdapter) -> None:
    adapter = external_widget
    document = adapter.parse(b"R12 value=10k\n")
    assert document.components == {"R12": {"value": "10k"}}
    assert adapter.render(document) == b"R12 value=10k\n"
    changed = adapter.parse(b"R12 value=4.7k\n")
    assert "R12 value 10k -> 4.7k" in __import__(
        "anygit.diffing", fromlist=["format_changes"]
    ).format_changes(adapter.diff(document, changed))


def test_external_merge_driver_accepts_different_format_id(
    external_widget: ExternalAdapter,
) -> None:
    base = b"R1 value=1\nR2 value=2\n"
    assert external_widget.parse(base).format_id == "widget-v1"
    Path("base").write_bytes(base)
    Path("ours").write_bytes(b"R1 value=3\nR2 value=2\n")
    Path("theirs").write_bytes(b"R1 value=1\nR2 value=4\n")
    code, _, err = invoke(
        ["merge-driver", "--format", "widget", "base", "ours", "theirs", "part.widget"]
    )
    assert code == 0, err
    assert Path("ours").read_bytes() == b"R1 value=3\nR2 value=4\n"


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


def test_conformance_rejects_serializer_that_ignores_merges(tmp_path: Path) -> None:
    class IgnoreMerge(ParseSerializeAdapter):
        id = "ignore"
        extensions = (".ignore",)

        def parse(self, data: bytes) -> Document:
            components: dict[str, dict[str, str]] = {}
            for line in data.decode("utf-8").splitlines():
                if not line.strip():
                    continue
                parts = line.split()
                fields = {}
                for part in parts[1:]:
                    name, value = part.split("=", 1)
                    fields[name] = value
                components[parts[0]] = fields
            return Document(format_id=self.id, components=components)

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del document
            if original is not None:
                return original
            return b"R12 footprint=0805 value=10k\n"

    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    texts = {
        "base": "R12 footprint=0805 value=10k\n",
        "ours": "R12 footprint=0805 value=4.7k\n",
        "theirs": "R12 footprint=1206 value=10k\n",
        "conflict_ours": "R12 footprint=0805 value=4.7k\n",
        "conflict_theirs": "R12 footprint=0805 value=1k\n",
    }
    for stem, text in texts.items():
        (fixtures / f"{stem}.ignore").write_text(text, encoding="utf-8")
    failures = check_adapter(IgnoreMerge(), fixtures)
    assert any("serializer ignored the merged document" in item for item in failures)


def test_test_adapter_rejects_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    secret = tmp_path.parent / "secret-fixture"
    secret.mkdir(exist_ok=True)
    (secret / "base.secret").write_text("keep\n", encoding="utf-8")
    for name in ("../secret-fixture", "foo/bar", "..", "/tmp/widget"):
        code, _out, err = invoke(["test-adapter", name])
        assert code == 2
        assert "identifier" in err
    assert (secret / "base.secret").read_text(encoding="utf-8") == "keep\n"


def test_new_adapter_does_not_overwrite_existing_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters = tmp_path / "src" / "anygit" / "adapters"
    adapters.mkdir(parents=True)
    (adapters / "__init__.py").write_text("", encoding="utf-8")
    fixture = tmp_path / "tests" / "fixtures" / "widget" / "ours.widget"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("keep me\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    code, _out, err = invoke(["new-adapter", "widget"])
    assert code == 2
    assert "already exists" in err
    assert fixture.read_text(encoding="utf-8") == "keep me\n"
    assert not (adapters / "widget.py").exists()


def test_plugin_failure_is_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    class Widget(Adapter):
        id = "widget"
        extensions = (".widget",)

        def parse(self, data: bytes) -> Document:
            raise NotImplementedError

        def render(self, document: Document, original: bytes | None = None) -> bytes:
            raise NotImplementedError

    class Good:
        name = "widget"

        @staticmethod
        def load() -> Widget:
            return Widget()

    class Bad:
        name = "bad"

        @staticmethod
        def load() -> Widget:
            raise RuntimeError("boom")

    monkeypatch.setattr(
        "importlib.metadata.entry_points",
        lambda group=None: [Bad(), Good()],
    )
    reset()
    assert any(adapter.id == "widget" for adapter in discover())


def test_plugins_load_when_discovered(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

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
            calls.append("load")
            return Widget()

    monkeypatch.setattr(
        "importlib.metadata.entry_points",
        lambda group=None: [Entry()],
    )
    reset()
    assert calls == []
    assert any(adapter.id == "widget" for adapter in discover())
    assert calls == ["load"]


def test_unsafe_plugin_id_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class Evil(Adapter):
        id = "widget;touch"
        extensions = (".evil",)

        def parse(self, data: bytes) -> Document:
            raise NotImplementedError

        def render(self, document: Document, original: bytes | None = None) -> bytes:
            raise NotImplementedError

    class Entry:
        name = "evil"

        @staticmethod
        def load() -> Evil:
            return Evil()

    monkeypatch.setattr(
        "importlib.metadata.entry_points",
        lambda group=None: [Entry()],
    )
    reset()
    assert all(";" not in adapter.id for adapter in discover())


def test_unsafe_external_id_is_not_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "--local", "anygit.adapter.evil-id.command", sys.executable)
    _git(repo, "config", "--local", "anygit.adapter.evil-id.extensions", ".evil")
    monkeypatch.chdir(repo)
    reset()
    assert all(adapter.id != "evil-id" for adapter in discover())


def test_bad_spec_does_not_block_other_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anygit.adapters as package

    (tmp_path / "parts.toml").write_text(_PARTS.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "bad.toml").write_text('id = "not an id"\n', encoding="utf-8")
    monkeypatch.setattr(package, "__path__", [str(tmp_path)])
    reset()
    assert any(adapter.id == "parts" for adapter in discover())


def _script(tmp_path: Path, body: str) -> ExternalAdapter:
    path = tmp_path / "adapter.py"
    path.write_text(body, encoding="utf-8")
    return ExternalAdapter("widget", (".widget",), f"{sys.executable} {path}")


def test_external_rejects_nonzero_exit(tmp_path: Path) -> None:
    adapter = _script(
        tmp_path,
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'version': 1, 'ok': True, 'document': {'components': {}}}))\n"
        "raise SystemExit(3)\n",
    )
    with pytest.raises(ValueError, match="exited 3"):
        adapter.parse(b"hi")


def test_external_rejects_bad_version_and_missing_fields(tmp_path: Path) -> None:
    missing_version = _script(
        tmp_path,
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'ok': True, 'document': {'components': {}}}))\n",
    )
    with pytest.raises(ValueError, match="version"):
        missing_version.parse(b"hi")

    missing_document = _script(
        tmp_path,
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'version': 1, 'ok': True}))\n",
    )
    with pytest.raises(ValueError, match="document"):
        missing_document.parse(b"hi")

    numeric = _script(
        tmp_path,
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'version': 1, 'ok': True, "
        "'document': {'components': {'R12': {'value': 10}}}}))\n",
    )
    with pytest.raises(ValueError, match="string"):
        numeric.parse(b"hi")

    bad_b64 = _script(
        tmp_path,
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'version': 1, 'ok': True, 'data_b64': '!!!!'}))\n",
    )
    with pytest.raises(ValueError, match="base64"):
        bad_b64.render(Document(format_id="widget", components={}))


def test_external_enforces_output_limit_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anygit.external as external

    huge = _script(tmp_path, "import sys\nsys.stdout.buffer.write(b'x' * 200)\n")
    monkeypatch.setattr(external, "MAX_OUTPUT_BYTES", 64)
    with pytest.raises(ValueError, match="size limit"):
        huge.parse(b"hi")

    slow = _script(tmp_path, "import time\ntime.sleep(5)\n")
    monkeypatch.setattr(external, "COMMAND_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(ValueError, match="timed out"):
        slow.parse(b"hi")
