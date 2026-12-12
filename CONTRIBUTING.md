# Contributing to Anygit

**Anygit — git anything.**

Contributions are under the Apache License 2.0, the same license as this repository. See [LICENSE](LICENSE). There is no contributor license agreement.

The design is [docs/DESIGN.md](docs/DESIGN.md). Phase 1 implements KiCad schematic (`.kicad_sch`) and LTspice (`.asc`).

## Add an adapter

Copy the template, implement the four methods, add fixtures, and open a pull request.

1. Copy `src/anygit/adapters/_template.py` to a new module under `src/anygit/adapters/`. The module name must not start with `_`. Discovery skips underscore names, so the template does not register itself.
2. Implement `parse`, `render`, `diff`, and `merge`. Set `id` and `extensions`. Export the instance as module-level `ADAPTER`.
3. Use the reference designator — the engineer's name for the part — as the component key. UUID-only changes are ignored.
4. Add fixtures and tests. Fixtures are LF, small, and synthetic. They contain no company data, personal data, secrets, tokens, or credentials. Cover a semantic value change (`R12 value 10k -> 4.7k`), a clean three-way merge, and a real conflict whose stderr contains `base='10k' ours='4.7k' theirs='1k'`.
5. Open a pull request. Describe the format, how to try `anygit diff` and `anygit merge-driver`, and that the change includes no secrets.

Leave `src/anygit/adapters/__init__.py` unchanged. `anygit.registry` imports every public submodule and registers `ADAPTER`.

`render` returns bytes that `parse` accepts. When `original` is provided, keep the syntax the adapter does not model. The dataclasses, textconv layout, diff lines, and conflict stderr format are in [docs/DESIGN.md](docs/DESIGN.md#adapter-interface).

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

The desktop tray and the visual diff viewer are specified in [docs/DESIGN.md](docs/DESIGN.md#later-companions). They are not phase 1 work. Phase 1 also leaves clean and smudge filters unset.
