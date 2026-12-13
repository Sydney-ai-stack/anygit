# Anygit design

**Anygit — git anything.**

This is the phase 1 design: principles, architecture, the adapter interface, three adapter tiers, how to add a format, binding legal rules, and the roadmap. The tray companion, the visual diff viewer, a community adapter index, and AI-assisted adapter drafting are specified here so later work uses the same adapters. They are not phase 1 code.

Phase 1 implements KiCad schematic (`.kicad_sch`) and LTspice (`.asc`). The tiers below are how further formats plug in. They are not extra formats.

## Principles

### Zero intrusion

Anygit never modifies commercial engineering software. It never requires a vendor plugin or vendor permission. It only reads the user's own files and, when Git asks a merge driver to, writes those same files.

KiCad and LTspice stay stock. Anygit sits next to them as a Git driver.

### No vendor permission

Phase 1 reads open text the user already stores in the repository. Parsing those files does not call a vendor API, load a vendor library, or ask a vendor to approve the integration.

Phase 2 may use an optional official API or an export the user produces. Anygit still does not patch, hook, or drive the commercial application, and it does not need the vendor to ship a plugin.

### Git-native

Git stays the interface people already have: the `git` command, GitHub, GitLab, and VS Code. Anygit wires three repository-local mechanisms:

- `.gitattributes` lines that select a diff driver and a merge driver
- a textconv diff driver (`git config --local diff.*`)
- a custom merge driver (`git config --local merge.*`)

`anygit init` uses `git config --local` only. It does not write `--global` or `--system` config.

### Trivial setup

Adoption is one path:

```bash
pip install anygit
anygit init
```

After upgrading, rerun `anygit init` to replace an old `recursive=binary` setting.

`anygit init [PATH]` scans `PATH` (default `.`) for known extensions, skips `.git`, and is idempotent. It writes or updates `.gitattributes` and local Git config. If `PATH` is not a Git repository, it runs `git init` there first.

The runtime dependency set is the Python standard library. Python is 3.11 or newer. The distribution is package `anygit` version `0.1.0` under `src/anygit`, with console script `anygit = anygit.cli:main`. Tests use pytest.

### Committed bytes stay the tool's bytes

Phase 1 installs no clean filter and no smudge filter. textconv is read-only: Git uses it to display a diff and does not store the textconv output as the blob.

The extension point, left unset by `anygit init`, is a future pair:

```text
filter.anygit-<id>.clean
filter.anygit-<id>.smudge
```

A later phase can enable that pair when a canonical `render` is stable enough that rewriting bytes is a deliberate choice. Phase 1 leaves the filter unset, so the committed file remains the file the engineering tool wrote.

## Architecture

```text
git diff / git merge
        |
        v
.gitattributes
  *.kicad_sch diff=anygit-kicad_sch merge=anygit-kicad_sch
  path/sheet.asc diff=anygit-ltspice merge=anygit-ltspice
        |
        +-- diff driver (textconv, read-only)
        |     anygit textconv -- <file>
        |       -> registry lookup by extension
        |       -> Adapter.parse
        |       -> normalized text on stdout
        |
        +-- merge driver
              anygit merge-driver --format <id> -- %O %A %B %P
                -> Adapter.parse on ancestor, current, other
                -> Adapter.merge
                -> Adapter.render written to current (%A)
                -> conflicts on stderr
```

### CLI

| Command | Behavior |
| --- | --- |
| `anygit init [PATH]` | Detect known files and wire Git for this repository. |
| `anygit textconv FILE` | Print the normalized text form. The format follows the file extension. |
| `anygit diff FILE_A FILE_B` | Print semantic change lines. Exit 0 if unchanged, 1 if changed, 2 on usage or parse error. |
| `anygit merge-driver --format FORMAT [--virtual-base] ANCESTOR CURRENT OTHER PATHNAME [MARKER_SIZE]` | Three-way merge. Write the result to `CURRENT`. `--format` is required. `--virtual-base` merges two common ancestors. `MARKER_SIZE` is Git's `%L` (default 7). Exit 0 if clean, 1 on a conflict, 129 on an I/O or `git merge-file` error. Exit 129 leaves `CURRENT` unchanged, unless `--virtual-base` is set, in which case the driver tries to mark the base as unresolved. |
| `anygit adapters` | Print one adapter id per line. |
| `anygit new-adapter NAME` | Write a skeleton module, a test, and `tests/fixtures/<name>/`. |
| `anygit test-adapter NAME` | Run conformance on that adapter's fixtures. Exit non-zero on failure. |

Git appends the path after `--`, so the configured textconv command is `anygit textconv --`. The merge driver is `anygit merge-driver --format <id> -- %O %A %B %P %L`. `anygit init` sets `merge.anygit-<id>.recursive` to `anygit-virtual-<id>`, and sets `merge.anygit-virtual-<id>.driver` to `anygit merge-driver --virtual-base --format <id> -- %O %A %B %P %L`. The ids are `kicad_sch` and `ltspice`.

### Registry

`anygit.registry` discovers every public submodule of `anygit.adapters`. It skips module names that start with `_`, imports the module, and registers the module-level `ADAPTER` instance.

`src/anygit/adapters/_template.py` is the copy source for a new adapter. The leading underscore keeps it out of discovery, so the template does not register itself.

New in-tree adapters leave `src/anygit/adapters/__init__.py` unchanged. Package scan stays. The registry also loads declarative specs, the entry-point group `anygit.adapters`, and external commands configured by path. Those sources are specified under [Adapter tiers](#adapter-tiers) and [External JSON protocol](#external-json-protocol). The first adapter with a given id wins. A later source with the same id is skipped.

### What `anygit init` writes

For each detected adapter and each of its patterns, and only when a matching file is present:

```text
"/demo/amp.asc" diff=anygit-ltspice merge=anygit-ltspice
*.kicad_sch diff=anygit-kicad_sch merge=anygit-kicad_sch
```

KiCad uses the extension glob. LTspice does not. An `.asc` file is wired by a quoted, root-anchored path, and only after a header check. Glob characters in that path are escaped, so a nested copy of the same name does not match. `init` decodes the sheet as UTF-16 when the bytes start with a UTF-16 BOM (`FF FE` or `FE FF`) or look like BOM-less UTF-16 LE or UTF-16 BE, and otherwise as UTF-8, including a UTF-8 BOM. A leading U+FEFF is then skipped. The first line must be exactly `Version 4` or `Version 4.1`, or the file must contain `SYMATTR`. `Version 40` does not match. `init` never writes a repo-wide `*.asc` pattern. A PGP `KEYS.asc` fails that check and stays untouched. Symlinks and other non-regular files are skipped.

Local config for KiCad, with the same shape for `ltspice`:

```text
git config --local diff.anygit-kicad_sch.textconv "anygit textconv --"
git config --local diff.anygit-kicad_sch.cachetextconv true
git config --local merge.anygit-kicad_sch.name "Anygit kicad_sch merge"
git config --local merge.anygit-kicad_sch.driver "anygit merge-driver --format kicad_sch -- %O %A %B %P %L"
git config --local merge.anygit-kicad_sch.recursive anygit-virtual-kicad_sch
git config --local merge.anygit-virtual-kicad_sch.driver "anygit merge-driver --virtual-base --format kicad_sch -- %O %A %B %P %L"
```

`ltspice` uses the same two keys, with id `ltspice`: `merge.anygit-ltspice.recursive` is `anygit-virtual-ltspice`, and that driver's command is `anygit merge-driver --virtual-base --format ltspice -- %O %A %B %P %L`.

If `merge.anygit-<id>.recursive` is already `binary` or `anygit-<id>`, `init` replaces it with `anygit-virtual-<id>` and prints a notice on stderr, for example `anygit: migrated merge.anygit-kicad_sch.recursive from binary to anygit-virtual-kicad_sch`. Any other value is left alone. A repository initialized before this driver should run `anygit init` again. Existing recursive entries are still upgraded when the scan finds no matching files.

LTspice symbols have no uuids. A simultaneous rename, move, and attribute edit cannot always be detected.

When no format adapter is installed, `init` still succeeds. `.gitattributes` stays absent, or it contains no Anygit lines.

### textconv layout

One component per line. Keys are sorted, fields inside a line are sorted, spaces and `=` in keys and values are escaped, the encoding is UTF-8, and the output ends with a newline. A final `unmodeled` line is the SHA-256 of the file bytes, so a change the adapter does not model still appears in `git diff`.

`anygit textconv tests/fixtures/ltspice/base.asc` prints:

```text
R12 tolerance=1% value=10k
unmodeled ef8cab3577e15e2c214c5224e6f117deb216f25f2e85bfad88da9a09b74585d9
```

`anygit textconv tests/fixtures/kicad/base.kicad_sch` uses the symbol uuid as the key and includes `reference=R12`.

### Semantic diff lines

`anygit.diffing.format_changes` joins lines sorted by `(key, field)`:

| Case | Line |
| --- | --- |
| Both sides set and different | `{key} {field} {before} -> {after}` |
| `before` is None | `{key} {field} added {after}` |
| `after` is None | `{key} {field} removed {before}` |

Example: `R12 value 10k -> 4.7k`

### Merge rules

Merge is a field-level three-way merge on the union of component keys and field names.

- An unchanged field, or a field changed on only one side, takes the changed side.
- Both sides change a field to the same value: take that value.
- Both sides change a field to different values: this is a conflict.
- A component that exists on only one side is taken.
- A component deleted on one side and unchanged on the other is deleted.
- A component deleted on one side and modified on the other is a conflict. The modified component is kept.
- Identical adds collapse to one copy.

LTspice uses the instance name (`SYMATTR InstName`) as the component key. KiCad uses the symbol `uuid`. The reference designator is a field (`reference`), and diff lines show that designator when it names one symbol, or `R12 [<uuid>]` when two identities share it. A symbol with no uuid uses the key `ref:<Reference>`, and only when that reference appears once. A uuid edit changes identity. UUID-only edits are not ignored.

On conflict the driver writes `CURRENT` with diff3 markers from `git merge-file --diff3`:

```text
<<<<<<< ours
...
||||||| base
...
=======
...
>>>>>>> theirs
```

The conflicted file does not keep only the `ours` side. Stderr still lists one line per semantic conflict, sorted. Marker width is `%L`, default 7. Bytes that still contain a NUL after decoding keep `ours`, write no markers, and exit 1. An I/O error or a `git merge-file` failure exits 129 and leaves `CURRENT` unchanged, unless `--virtual-base` is set, in which case the driver tries to mark the base as unresolved.

```text
anygit conflict: {pathname}
R12 value: base='10k' ours='4.7k' theirs='1k'
```

The process exits 1 when there is at least one conflict.

### Merge limits

The merge driver runs when local Git asks for a content merge and this repository has the driver configured. `anygit init` writes that command with `git config --local` only.

GitHub's server-side merge button never runs custom merge drivers. The button merges on GitHub's servers, and those servers do not execute `anygit merge-driver`. A pull request merged in the browser is a textual merge of the committed bytes. The semantic merge runs when you `git merge` locally in a clone where `anygit init` has been run, and then push the result.

Git calls the driver for a path when both sides changed that file relative to the merge base. A file touched on only one side is taken as that side, and the driver is not started.

`.gitattributes` can name `merge=anygit-<id>` before the driver command exists. A fresh clone has the attribute file and does not have the local config until `anygit init`. Until then Git uses its built-in line merge for that path.

On a conflict the driver exits 1 and Git marks the path conflicted. The working-tree file contains the diff3 markers, except when the decoded bytes still contain a NUL, which keeps `ours`. Phase 1 installs no clean or smudge filter. The blob that is committed is the file that gets staged after the merge. Exit 129 is a driver failure, not a conflict. It does not replace `CURRENT`, except when `--virtual-base` is set and the driver marks that base unresolved.

Nested merges use the virtual driver named by `merge.anygit-<id>.recursive`. LTspice has no uuids, so a simultaneous rename, move, and attribute edit cannot always be detected.

### Phase 1 format behavior

Three shared scenarios define the adapter bar:

1. **Semantic diff.** Base component `R12` value `10k` compared with `4.7k` yields `R12 value 10k -> 4.7k`.
2. **Clean three-way.** Base `R12` value is `10k`, and footprint or tolerance is unchanged. Ours sets value to `4.7k`. Theirs changes the other field: `footprint` for KiCad, or `tolerance` for LTspice from `1%` to `5%`. The merge contains both updates and zero conflicts.
3. **Real conflict.** Ours sets value to `4.7k`, theirs sets value to `1k`, from the same base. There is one conflict on `R12 value`. Stderr contains `base='10k' ours='4.7k' theirs='1k'`.

**KiCad (`.kicad_sch`).** An s-expression schematic. `parse` reads each `symbol`. The component key is the symbol `uuid`. `property` entries `Reference`, `Value`, and `Footprint` become fields `reference`, `value`, and `footprint`. `render` returns a schematic that `parse` can read again. When `original` bytes are provided, unrelated s-expression content is preserved. Changing only the uuid is a different symbol, not a no-op.

**LTspice (`.asc`).** A text sheet. A component is a `SYMBOL` line plus the following `SYMATTR` lines until the next `SYMBOL`, `WIRE`, `FLAG`, or `TEXT`. `SYMATTR InstName` is the key. `SYMATTR Value` is field `value`. A tolerance `SYMATTR` (`SpiceLine` or `Tol`) is field `tolerance`. `render` emits text that `parse` accepts. A merge keeps the encoding, BOM, and line endings of ours.

## Adapter interface

Module `anygit.adapter`:

```python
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
    # key -> field -> value. KiCad's key is the symbol uuid.
    # LTspice's key is the instance name.
    components: dict[str, dict[str, str]]

@dataclass
class MergeResult:
    document: Document
    conflicts: list[Conflict]

class Adapter:
    id: str
    extensions: tuple[str, ...]

    def parse(self, data: bytes) -> Document: ...
    def render(self, document: Document, original: bytes | None = None) -> bytes: ...
    def diff(self, before: Document, after: Document) -> list[FieldChange]: ...
    def merge(self, base: Document, ours: Document, theirs: Document) -> MergeResult: ...
```

`parse` turns file bytes into a `Document`. `render` turns a `Document` back into bytes. `original` is the surrounding file when the adapter can splice fields into syntax it does not model. `diff` returns field changes. `merge` returns the merged document and any conflicts.

The CLI owns presentation: `format_changes`, the textconv line layout, and the conflict lines on stderr. Adapters stay on the document model.

## Adapter tiers

The `Adapter` class above keeps working. It is tier c. Phase 1 adds two thinner tiers in front of the same `Document`, diff lines, textconv layout, and merge driver. KiCad schematic and LTspice remain the engineering formats this phase implements. One of them may be tier b. The other may stay tier c.

### Tier a: declarative

A small TOML spec names the files and the fields. The built-in engine parses them for semantic diff. It does not write a changed document back into an existing file. Preferred encoding is TOML, read with the standard-library `tomllib`, so the core does not take a YAML dependency when the stdlib is enough. A YAML spec is acceptable only when the author already has one and a tiny parser is enough. Do not add a heavy dependency for this tier.

Fields:

| Field | Meaning |
| --- | --- |
| `id` | Adapter id. |
| `globs` | Patterns `init` matches, such as `*.demo.xml`. |
| `container` | One of `xml`, `json`, `zip-xml`, `ini`. |
| `entity` | The node, element, object, or section that is one component. |
| `identity` | The field that becomes the `Document` key (the reference designator). |
| `highlight` | Fields copied onto the component and shown in diff and textconv. |

```toml
id = "demo_xml"
globs = ["*.demo.xml"]
container = "xml"
entity = "part"
identity = "ref"
highlight = ["value"]
```

Phase 1 ships one tiny example under `examples/declarative/` and a spec the registry loads. That example demonstrates the engine. It is not a claim that a further engineering format is implemented.

The generic engine parses the container into a `Document` for diff and textconv. `render` with no original bytes can create a new file. `render` with original bytes returns those bytes only when the components are unchanged. A different document raises an error: declarative adapters are diff-only for existing files. The merge driver does not use this render to update an existing file. It falls back to a text merge, or keeps `ours` when the file contains a NUL byte.

### Tier b: minimal code

Implement only `parse` and `serialize` to a `Document`. Core supplies diff, merge, conflict reporting, textconv, and the merge driver.

```python
class MiniAdapter:
    id: str
    extensions: tuple[str, ...]

    def parse(self, data: bytes) -> Document: ...
    def serialize(self, document: Document, original: bytes | None = None) -> bytes: ...
```

`serialize` is the same direction as tier c `render`: `Document` in, file bytes out. `original` is the surrounding file when the author can splice fields into syntax they do not model.

### Tier c: custom

A full `Adapter` with its own semantic rules and its own `diff` and `merge`. The class in [Adapter interface](#adapter-interface) is this tier. Use it when field-level three-way merge is not the right strategy for the format.

### `anygit new-adapter`

```text
anygit new-adapter <name>
```

The name is a public module name and must not start with `_`. The command writes:

- `src/anygit/adapters/<name>.py` — a tier-b skeleton (`id`, `extensions`, `parse`, `serialize`, module-level `ADAPTER`)
- `tests/test_<name>.py`
- `tests/fixtures/<name>/`

Authors who need a custom merge replace the skeleton with a tier-c `Adapter` (`render`, `diff`, `merge`) or start from `src/anygit/adapters/_template.py`. The skeleton does not register the template, and it does not edit `src/anygit/adapters/__init__.py`.

### `anygit test-adapter`

```text
anygit test-adapter <name>
```

Runs conformance on `tests/fixtures/<name>/`. `kicad_sch` also looks in `tests/fixtures/kicad`. Each role uses the canonical stem when that file exists, otherwise a built-in descriptive name:

| Role | Stems | Contents |
| --- | --- | --- |
| `base` | `base` | Component `R12`, value `10k`. |
| `ours` | `ours`, `r12_value_4k7` | `R12` value `4.7k`. Other highlight fields unchanged. |
| `theirs` | `theirs`, `r12_footprint_0603`, `r12_tolerance_5` | `R12` value still `10k`. One other field changed. |
| `conflict_ours` | `conflict_ours`, `r12_value_4k7` | `R12` value `4.7k`. |
| `conflict_theirs` | `conflict_theirs`, `r12_value_1k` | `R12` value `1k`. |

The extension may vary. Two files with the same stem are an error. The checks are:

1. Lossless round-trip: `parse` of the `serialize` or `render` output equals the parsed `Document`.
2. Diff correctness: `R12 value 10k -> 4.7k`.
3. Clean three-way merge.
4. Conflict detection: `R12 value` with `base='10k' ours='4.7k' theirs='1k'`.

The process exits non-zero if any check fails.

## External JSON protocol

This is the contract implemented in `src/anygit/external.py`.

An external adapter is an executable configured with repository-local Git config only (never `--global`):

```text
git config --local anygit.adapter.<id>.command "<executable> [args]"
git config --local anygit.adapter.<id>.extensions ".widget .other"
```

`extensions` may use spaces or commas. The command string is split into arguments. The process is not invoked through a shell. The executable is not a vendor SDK and is not copied into this repository.

Anygit writes one UTF-8 JSON object to the executable's stdin and reads one UTF-8 JSON object from stdout. Requests use `"version": 1`.

`parse` and `render` are required. `diff` and `merge` are optional. An unsupported optional operation still exits 0 and responds with `{"version": 1, "ok": false, "error": "unsupported"}`. Anygit then uses the built-in field-level diff and merge on the parsed documents. A failure is `{"version": 1, "ok": false, "error": "<message>"}`.

`before`, `after`, `base`, `ours`, and `theirs` use the same document object as `parse`. Null field values on changes and conflicts are JSON `null`. `original_b64` is sent only when the caller has original bytes.

The process must exit 0. `version` must be the integer 1 and `ok` must be a boolean. `data_b64` is standard base64, decoded with validation (`validate=True`), so a non-alphabet character or bad padding is an error. Missing required fields, a repeated JSON key, a non-zero exit, a different version, or more than 8 MiB of output is an error. Stdout and stderr are each capped at 8 MiB (`8 * 1024 * 1024` bytes). The whole exchange, including waiting for the process to exit, is limited to 30 seconds. A non-zero exit is reported before the body is parsed. Empty stdout, non-UTF-8 output, a JSON value that is not an object, and a duplicate key are errors.

Required response fields:

| Operation | Required on success |
| --- | --- |
| every response | `version` (integer `1`), `ok` (boolean) |
| `parse` | `document` |
| `render` | `data_b64` (string) |
| `diff` | `changes` |
| `merge` | `document`, `conflicts` |

`document` is an object and must include `components`. Each component key is a non-empty string. Each field name is a string and each field value is a string. `format_id`, when present and not null, is a string; otherwise the configured adapter id is used.

Each change object must include `key`, `field`, `before`, and `after`. Each conflict object must include `key`, `field`, `base`, `ours`, and `theirs`. `key` and `field` are strings. `before`, `after`, `base`, `ours`, and `theirs` are strings or `null`, and the keys must be present. `changes` and `conflicts` are arrays of objects.

`parse`:

```json
{"version": 1, "op": "parse", "data_b64": "<base64 file bytes>"}
```

```json
{"version": 1, "ok": true, "document": {"format_id": "<id>", "components": {"R12": {"value": "10k"}}}}
```

`render`:

```json
{"version": 1, "op": "render", "document": {"format_id": "<id>", "components": {}}, "original_b64": "<base64 or omitted>"}
```

```json
{"version": 1, "ok": true, "data_b64": "<base64 file bytes>"}
```

`diff` (optional):

```json
{"version": 1, "op": "diff", "before": {"format_id": "<id>", "components": {}}, "after": {"format_id": "<id>", "components": {}}}
```

```json
{"version": 1, "ok": true, "changes": [{"key": "R12", "field": "value", "before": "10k", "after": "4.7k"}]}
```

`merge` (optional). `base`, `ours`, and `theirs` are document objects, the same shape as `parse`:

```json
{"version": 1, "op": "merge", "base": {"format_id": "<id>", "components": {"R12": {"value": "10k"}}}, "ours": {"format_id": "<id>", "components": {"R12": {"value": "4.7k"}}}, "theirs": {"format_id": "<id>", "components": {"R12": {"value": "1k"}}}}
```

```json
{"version": 1, "ok": true, "document": {"format_id": "<id>", "components": {}}, "conflicts": [{"key": "R12", "field": "value", "base": "10k", "ours": "4.7k", "theirs": "1k"}]}
```

An unsupported optional operation still has to exit 0 and still has to send `"version": 1` and `"ok": false`, with `"error": "unsupported"`. Any other `error` string is a failure. An empty or non-string `error` is reported as a failure.

Python packages can register without an executable. The entry-point group `anygit.adapters` loads an Adapter instance, an Adapter subclass, or a zero-argument factory. Package scan of `anygit.adapters` still runs.

## Entry points

A third-party package registers an adapter without editing core by publishing the entry-point group `anygit.adapters`. The loaded object is an Adapter instance, an Adapter subclass (constructed with no arguments), or a zero-argument factory that returns an Adapter. Package scan still runs. The first id wins, so a packaged adapter is not replaced by an entry point.

```toml
[project.entry-points."anygit.adapters"]
example = "example_adapter:ADAPTER"
```

`pip install anygit-<name>` is the expected distribution name.

## How to add an adapter

Pick the thinnest tier that can express the format.

1. Tier a: add a TOML spec (see [Tier a](#tier-a-declarative)) when the file is `xml`, `json`, `zip-xml`, or `ini` and field-level merge is enough.
2. Tier b: `anygit new-adapter <name>`, then implement `parse` and `serialize`.
3. Tier c: copy `src/anygit/adapters/_template.py` to a public module under `src/anygit/adapters/`. The file name must not start with `_`. Implement `parse`, `render`, `diff`, and `merge`, and export `ADAPTER`.
4. Out of tree: an entry point in group `anygit.adapters`, or an external executable that speaks the JSON protocol.

Then:

1. For LTspice, use the instance name as the component key. For KiCad, use the symbol uuid. Do not drop a uuid-only edit.
2. Add small synthetic fixtures (LF, no company data, no personal data, no secrets) and record each file's source and license in `tests/fixtures/PROVENANCE.md`. See [LEGAL.md](../LEGAL.md).
3. Run `anygit test-adapter <name>`. Cover the three shared scenarios above. A test Git repository sets `user.name` to `Anygit CI` and `user.email` to `anygit-ci@example.com` with `git config --local` inside that repository only.
4. Open a pull request under the Apache License 2.0 with a Developer Certificate of Origin sign-off (`git commit -s`).

Do not edit `src/anygit/adapters/__init__.py`. Do not vendor a vendor SDK, DLL, header, or proprietary library. The short checklist for a domain engineer is [CONTRIBUTING.md](../CONTRIBUTING.md).

## Known limitations

- After upgrading Anygit, rerun `anygit init` to replace an old `recursive=binary` setting.
- KiCad items without a uuid (`bus_alias`, `title_block`, `sheet_instances`) are only partly checked.
- KiCad may over-conflict, with whole-file markers and no data loss, on different cells of one table, on a reference clash plus an edit of another symbol, and when a wire or other non-symbol item is deleted on one side and moved or edited on the other.
- LTspice has no uuids, so a simultaneous rename, move, and edit can slip through. LTspice merges keep ours' line endings.
- Criss-cross histories with three or more merge bases need a manual merge. When two merge bases conflict, both must yield the same verified result. A nested unresolved virtual base is not merged automatically.

## Roadmap

### Phase 1 — open text

In this order:

1. KiCad schematic (`.kicad_sch`) — implemented in this phase.
2. LTspice (`.asc`) — implemented in this phase.
3. MATLAB / Simulink.
4. Aspen Plus (`.bkp`).
5. PLCopen XML and TIA Portal exports.
6. IFC.

Items 1 and 2 are the formats this phase implements. Items 3 through 6 are the remainder of the phase 1 sequence.

### Phase 2 — closed binaries

Closed formats are in scope only through an optional official API or an export the user produces. Anygit still does not modify the vendor application.

The phase 2 list: Altium, Cadence, AutoCAD, SolidWorks, Revit, ANSYS, Abaqus, EPLAN, Mitsubishi GX Works, Rockwell Studio 5000, WinCC, ChemDraw, Gaussian, Minitab, and other KiCad and board binaries.

### Later companions

The tray, the viewer, the community adapter index, and AI-assisted adapter drafting are design only. They are not phase 1 code. The tray and the viewer call `anygit.registry` and the same adapter tiers. Neither one grows a second parser.

#### Tray companion

A small local process watches the working tree for saves of extensions the registry already knows. On save it snapshots the repository the user already has: it stages those paths and creates a commit. The commit message can include a one-line summary from the diff against `HEAD`: the adapter's own `diff` on tier c, otherwise the core diff of the two parsed documents.

The watch uses filesystem notifications and Git. The tray does not inject code into KiCad, LTspice, or any other tool, and it does not require a vendor plugin. Its Git config stays repository-local. It is optional. Phase 1 remains `anygit init` and ordinary `git` commands.

The snapshot commit stores the tool's original bytes, the same rule as phase 1's unset clean/smudge filters. `Adapter.parse` is used to summarize the save, not to rewrite the blob.

#### Visual diff viewer

A local viewer takes two blobs — the working tree against `HEAD`, or any two revisions — and calls `Adapter.parse` on each, then `Adapter.diff`. It shows each `FieldChange`: reference designator, field name, before, and after. For a format with a stable layout (KiCad symbols, LTspice `SYMBOL` blocks) it can mark the changed component in a side-by-side view of that semantic model.

The viewer is a read-only surface on the adapter API. `git diff` textconv remains the terminal path. The viewer does not write the schematic as part of this design.

### Community adapter index

A later public catalog of third-party `anygit-<name>` packages and external commands, so a reader can find a format without reading source. Phase 1 discovery stays entry points, the in-tree package scan, declarative specs, and a configured command path. The index is not a runtime dependency and is not built in this phase.

### AI-assisted adapter drafting

A later helper that proposes a declarative TOML spec, or a tier-b `parse` / `serialize` skeleton, from a sample file the user supplies and the fields they name. It is not built in this phase. A draft is an ordinary contribution: it still has to be original work, carry fixture provenance, and follow the format-priority rules below. Drafting is not a path around the rule against reverse engineering undocumented proprietary binaries.

## Binding legal rules

These rules bind the project. [LEGAL.md](../LEGAL.md) states them again for readers and states that they are not legal advice. Maintainers should seek counsel before commercialization.

1. Anygit never modifies, patches, decompiles, or circumvents commercial software or its license checks. It only reads and writes the user's own files.
2. Format priority is published specifications and open standards (IFC, STEP, DXF, PLCopen XML), the KiCad schematic text format, and vendors' official public APIs or exports. LTspice `.asc` is plain text read from the user's files. It is not treated as a published open standard. Core does not reverse engineer undocumented proprietary binaries. Closed formats go through official APIs using the user's own installed software.
3. The project never vendors or redistributes vendor SDKs, DLLs, headers, or proprietary libraries.
4. Fixtures are files we generate, or files whose license explicitly allows redistribution. Every fixture's provenance (source and license) is recorded in `tests/fixtures/PROVENANCE.md`. Every file under `tests/fixtures/` except `PROVENANCE.md` is named in that file. Adapter authors add their rows when they add fixtures.
5. Trademarks are used only descriptively, as in "supports KiCad files". The project ships no vendor logos. The non-affiliation and trademark disclaimer is in [LEGAL.md](../LEGAL.md) and [README.md](../README.md).
6. Contributions use a Developer Certificate of Origin sign-off (`git commit -s`). Contributions must be original work. They must not include employer confidential information or knowledge obtained in violation of a software license or an end-user license agreement.
7. [LEGAL.md](../LEGAL.md) states that this is not legal advice and that maintainers should seek counsel before commercialization.

## License

Apache License 2.0. See [LICENSE](../LICENSE).
