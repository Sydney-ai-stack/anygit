# Anygit design

**Anygit — git anything.**

This is the phase 1 design: principles, architecture, the adapter interface, how to add a format, and the roadmap. The tray companion and the visual diff viewer are specified here so later work uses the same adapters. They are not phase 1 code.

Phase 1 implements KiCad schematic (`.kicad_sch`) and LTspice (`.asc`).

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
  *.<ext> diff=anygit-<id> merge=anygit-<id>
        |
        +-- diff driver (textconv, read-only)
        |     anygit textconv <file>
        |       -> registry lookup by extension
        |       -> Adapter.parse
        |       -> normalized text on stdout
        |
        +-- merge driver
              anygit merge-driver --format <id> %O %A %B %P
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
| `anygit merge-driver --format FORMAT ANCESTOR CURRENT OTHER PATHNAME` | Three-way merge. Write the result to `CURRENT`. Exit 0 if clean, 1 if any conflict. |
| `anygit adapters` | Print one adapter id per line. |

Git appends the path to the textconv command, so the configured command is `anygit textconv`. The merge-driver argument order is Git's `%O %A %B %P` after `--format`.

### Registry

`anygit.registry` discovers every public submodule of `anygit.adapters`. It skips module names that start with `_`, imports the module, and registers the module-level `ADAPTER` instance.

`src/anygit/adapters/_template.py` is the copy source for a new adapter. The leading underscore keeps it out of discovery, so the template does not register itself.

New adapters leave `src/anygit/adapters/__init__.py` unchanged. Discovery is automatic.

### What `anygit init` writes

For each detected adapter and each of its patterns, and only when a matching file is present:

```text
*.kicad_sch diff=anygit-kicad_sch merge=anygit-kicad_sch
*.asc diff=anygit-ltspice merge=anygit-ltspice
```

An `.asc` file is treated as LTspice when it starts with `Version 4` or contains `SYMATTR`. Other `.asc` files are left unwired.

Local config for KiCad, with the same shape for `ltspice`:

```text
git config --local diff.anygit-kicad_sch.textconv "anygit textconv"
git config --local diff.anygit-kicad_sch.cachetextconv true
git config --local merge.anygit-kicad_sch.name "Anygit kicad_sch merge"
git config --local merge.anygit-kicad_sch.driver "anygit merge-driver --format kicad_sch %O %A %B %P"
```

When no format adapter is installed, `init` still succeeds. `.gitattributes` stays absent, or it contains no Anygit lines.

### textconv layout

One component per line. Keys are sorted, fields inside a line are sorted, the encoding is UTF-8, and the output ends with a newline:

```text
R12 footprint=Resistor_SMD:R_0805_2012Metric tolerance=1% value=10k
```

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
- Both sides change a field to different values: this is a conflict. The rendered file keeps `ours`.
- A component that exists on only one side is taken.
- A component deleted on one side and unchanged on the other is deleted.
- A component deleted on one side and modified on the other is a conflict. The modified component is kept.
- Identical adds collapse to one copy.

The component key is the reference designator, the name an engineer uses for the part. It is not a tool UUID. UUID-only edits in a KiCad schematic produce no semantic change.

On conflict the driver still writes `CURRENT`, with `ours` kept for conflicted fields, and prints stderr lines, one per conflict, sorted:

```text
anygit conflict: {pathname}
R12 value: base='10k' ours='4.7k' theirs='1k'
```

The process exits 1 when there is at least one conflict.

### Phase 1 format behavior

Three shared scenarios define the adapter bar:

1. **Semantic diff.** Base component `R12` value `10k` compared with `4.7k` yields `R12 value 10k -> 4.7k`.
2. **Clean three-way.** Base `R12` value is `10k`, and footprint or tolerance is unchanged. Ours sets value to `4.7k`. Theirs changes the other field: `footprint` for KiCad, or `tolerance` for LTspice from `1%` to `5%`. The merge contains both updates and zero conflicts.
3. **Real conflict.** Ours sets value to `4.7k`, theirs sets value to `1k`, from the same base. There is one conflict on `R12 value`. Stderr contains `base='10k' ours='4.7k' theirs='1k'`.

**KiCad (`.kicad_sch`).** An s-expression schematic. `parse` reads each `symbol` and its `property` entries `Reference`, `Value`, and `Footprint`. `Reference` is the key. Diff fields are `value` and `footprint`. `render` returns a schematic that `parse` can read again. When `original` bytes are provided, unrelated s-expression content is preserved.

**LTspice (`.asc`).** A text sheet. A component is a `SYMBOL` line plus the following `SYMATTR` lines until the next `SYMBOL`, `WIRE`, `FLAG`, or `TEXT`. `SYMATTR InstName` is the key. `SYMATTR Value` is field `value`. A tolerance `SYMATTR` (`SpiceLine` or `Tol`) is field `tolerance`. `render` emits Version 4 text that `parse` accepts.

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
    # key -> field -> value. key is the engineer's name (reference designator).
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

## How to add an adapter

1. Copy `src/anygit/adapters/_template.py` to a public module under `src/anygit/adapters/`. The file name must not start with `_`.
2. Set `id` and `extensions`. Implement `parse`, `render`, `diff`, and `merge`.
3. Bind the instance to a module-level name `ADAPTER`.
4. Use the reference designator as the component key.
5. Add small synthetic fixtures (LF, no company data, no personal data, no secrets) and tests for the three shared scenarios above. A test Git repository sets `user.name` to `Anygit CI` and `user.email` to `anygit-ci@example.com` with `git config --local` inside that repository only.
6. Open a pull request under the Apache License 2.0.

`anygit.registry` imports the new module on its own. Do not edit `src/anygit/adapters/__init__.py`. The short checklist for a domain engineer is [CONTRIBUTING.md](../CONTRIBUTING.md).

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

The tray and the viewer are design only. They are not phase 1 code. Both call `anygit.registry` and the same `Adapter` instances. Neither one grows a second parser.

#### Tray companion

A small local process watches the working tree for saves of extensions the registry already knows. On save it snapshots the repository the user already has: it stages those paths and creates a commit. The commit message can include a one-line summary from `Adapter.diff` against `HEAD`.

The watch uses filesystem notifications and Git. The tray does not inject code into KiCad, LTspice, or any other tool, and it does not require a vendor plugin. Its Git config stays repository-local. It is optional. Phase 1 remains `anygit init` and ordinary `git` commands.

The snapshot commit stores the tool's original bytes, the same rule as phase 1's unset clean/smudge filters. `Adapter.parse` is used to summarize the save, not to rewrite the blob.

#### Visual diff viewer

A local viewer takes two blobs — the working tree against `HEAD`, or any two revisions — and calls `Adapter.parse` on each, then `Adapter.diff`. It shows each `FieldChange`: reference designator, field name, before, and after. For a format with a stable layout (KiCad symbols, LTspice `SYMBOL` blocks) it can mark the changed component in a side-by-side view of that semantic model.

The viewer is a read-only surface on the adapter API. `git diff` textconv remains the terminal path. The viewer does not write the schematic as part of this design.

## License

Apache License 2.0. See [LICENSE](../LICENSE).
