# Contributing to Anygit

**Anygit — git anything.**

Contributions are under the Apache License 2.0, the same license as this repository. See [LICENSE](LICENSE). There is no contributor license agreement. Binding legal rules, including the statement that they are not legal advice, are in [LEGAL.md](LEGAL.md).

The design is [docs/DESIGN.md](docs/DESIGN.md). Phase 1 implements KiCad schematic (`.kicad_sch`) and LTspice (`.asc`).

## Sign-off

Every commit uses a Developer Certificate of Origin sign-off:

```bash
git commit -s
```

That appends a `Signed-off-by` line. The name and email belong in that git trailer. Do not put personal data into source, docs, fixtures, or CI.

By signing off you certify that you can submit the change under the Apache License 2.0, and that all of the following are true:

- The contribution is your original work.
- It does not include employer confidential information.
- It does not include knowledge obtained in violation of a software license or an end-user license agreement (EULA).

## Original work and proprietary material

Do not vendor or redistribute vendor SDKs, DLLs, headers, or proprietary libraries. A format that needs a vendor library calls the user's own installed software through an official API or export, as [LEGAL.md](LEGAL.md) describes. Core does not reverse engineer undocumented proprietary binaries.

## Add an adapter

Pick the thinnest tier in [docs/DESIGN.md](docs/DESIGN.md#adapter-tiers).

1. Declarative (tier a): add a TOML spec for an `xml`, `json`, `zip-xml`, or `ini` container when field-level merge is enough.
2. Minimal code (tier b): run `anygit new-adapter <name>`. It writes `src/anygit/adapters/<name>.py`, a test, and `tests/fixtures/<name>/`. Implement `parse` and `serialize`. Set `id` and `extensions`. Export `ADAPTER`.
3. Custom (tier c): copy `src/anygit/adapters/_template.py` to a new module under `src/anygit/adapters/`. The module name must not start with `_`. Discovery skips underscore names, so the template does not register itself. Implement `parse`, `render`, `diff`, and `merge`. Set `id` and `extensions`. Export the instance as module-level `ADAPTER`.
4. Out of tree: publish entry-point group `anygit.adapters`, or an executable that speaks the JSON protocol in [docs/DESIGN.md](docs/DESIGN.md#external-json-protocol).

Then:

1. For LTspice, use the instance name as the component key. For KiCad, use the symbol uuid. A uuid-only edit is a real change.
2. Add fixtures under `tests/fixtures/<name>/`. `kicad_sch` also accepts `tests/fixtures/kicad`. Each role uses `base`, or `ours` / `r12_value_4k7`, `theirs` / `r12_footprint_0603` / `r12_tolerance_5`, `conflict_ours` / `r12_value_4k7`, and `conflict_theirs` / `r12_value_1k`. `base` is `R12` value `10k`. Run `anygit test-adapter <name>`. Fixtures are LF, small, and synthetic. The checks expect `R12 value 10k -> 4.7k` and a conflict whose stderr contains `base='10k' ours='4.7k' theirs='1k'`.
3. Open a pull request signed off with `git commit -s`. Describe the format, how to try `anygit diff` and `anygit merge-driver`, and that the change includes no secrets.

## Fixture provenance

A fixture is a file we generate, or a file whose license explicitly allows redistribution. Record every fixture's path, source, and license in `tests/fixtures/PROVENANCE.md`:

```markdown
| Path | Source | License |
| --- | --- | --- |
| tests/fixtures/<name>/base.kicad_sch | generated for Anygit | Apache-2.0 |
```

Every file under `tests/fixtures/` except `PROVENANCE.md` has a row. Add the rows in the same change as the fixtures. Fixtures contain no company data, personal data, secrets, tokens, or credentials.

Leave `src/anygit/adapters/__init__.py` unchanged. `anygit.registry` imports every public submodule and registers `ADAPTER`.

`anygit init` writes `merge.anygit-<id>.recursive` as `anygit-virtual-<id>` for `kicad_sch` and `ltspice`. It writes `merge.anygit-virtual-<id>.driver` as `anygit merge-driver --virtual-base --format <id> -- %O %A %B %P %L`. An old value of `binary` or `anygit-<id>` is replaced, with a notice on stderr. A user-set value is left alone. Existing repositories should run `anygit init` again. LTspice has no uuids, so a simultaneous rename, move, and attribute edit cannot always be detected.

`render` returns bytes that `parse` accepts. When `original` is provided, keep the syntax the adapter does not model. The dataclasses, textconv layout, diff lines, and conflict stderr format are in [docs/DESIGN.md](docs/DESIGN.md#adapter-interface).

## Known limitations

After upgrading, rerun `anygit init` to replace an old `recursive=binary` setting. KiCad items without a uuid (`bus_alias`, `title_block`, `sheet_instances`) are only partly checked. KiCad may over-conflict, with whole-file markers and no data loss, on different cells of one table, on a reference clash plus an edit of another symbol, and when a wire or other non-symbol item is deleted on one side and moved or edited on the other. LTspice has no uuids, so a simultaneous rename, move, and edit can slip through, and LTspice merges keep ours' line endings. Criss-cross histories with three or more merge bases need a manual merge. The same list is in [docs/DESIGN.md](docs/DESIGN.md#known-limitations).

## Tests

Runtime code uses the Python standard library. The dev extra is pytest. Python is 3.11 or newer.

```bash
pip install -e ".[dev]"
pytest
```

A temporary Git repository in a test sets its identity only inside that repository:

```bash
git config --local user.name "Anygit CI"
git config --local user.email "anygit-ci@example.com"
```

Use `git config --local` for Anygit wiring as well. Keep real names and real addresses out of fixtures, docs, and CI.

## Pull requests

Say what changed, how to try it, and that no secrets are included. Phase 1 CI runs on GitHub Actions (`ubuntu-latest`, Python 3.11 and 3.12) with `pip install -e ".[dev]"` and `pytest`, using `actions/checkout` and `actions/setup-python`. CI does not embed secrets.

The desktop tray, the visual diff viewer, a community adapter index, and AI-assisted adapter drafting are specified in [docs/DESIGN.md](docs/DESIGN.md#later-companions). They are not phase 1 work. Phase 1 also leaves clean and smudge filters unset.
