# Legal

**Anygit — git anything.**

These are binding project rules. This document is not legal advice. It does not create an attorney-client relationship. Maintainers should seek qualified counsel before commercialization, before shipping Anygit inside a product, or before relying on these rules for a legal conclusion.

The same rules are stated for contributors in [docs/DESIGN.md](docs/DESIGN.md#binding-legal-rules) and [CONTRIBUTING.md](CONTRIBUTING.md).

## 1. No modification of commercial software

Anygit never modifies, patches, decompiles, or circumvents commercial software or its license checks. It only reads and writes the user's own files.

## 2. Format priority

Preferred sources, in order, are published specifications and open standards, then a vendor's official public API or export. Published specifications and open standards named here include IFC, STEP, DXF, and PLCopen XML. KiCad schematic files are open text documented by the KiCad project. LTspice `.asc` files are plain text this project reads from the user's own files. That sheet format is not a published open standard, and this project does not describe it as one.

Core does not reverse engineer undocumented proprietary binaries. A closed format is in scope only through an official API that uses the user's own installed software, or through an export that software already writes.

Naming a format on the roadmap is not a claim that the format is implemented. Phase 1 implements KiCad schematic files (`.kicad_sch`) and LTspice files (`.asc`).

## 3. No vendored vendor code

The project never vendors or redistributes vendor SDKs, DLLs, headers, or proprietary libraries. Dependencies that implement an open standard stay under licenses that allow redistribution. A proprietary library stays on the user's machine.

## 4. Fixture provenance

A fixture in this repository is a file we generate, or a file whose license explicitly allows redistribution.

Every fixture's provenance, meaning its source and its license, is recorded in `tests/fixtures/PROVENANCE.md`. Every file under `tests/fixtures/` except `PROVENANCE.md` is named in that file. People adding an adapter add their rows in the same change as their fixtures.

Fixtures are LF, small, and synthetic. They contain no company data, personal data, secrets, tokens, or credentials.

## 5. Trademarks

Trademarks appear only in a descriptive way, for example "supports KiCad files". The repository does not include vendor logos.

KiCad, LTspice, and every other product name in this repository are trademarks of their respective owners. Anygit is an independent project. Anygit is not affiliated with, endorsed by, or sponsored by those owners.

## 6. Contributions

Each commit carries a Developer Certificate of Origin sign-off, created with `git commit -s`.

Contributions must be original work. They must not include employer confidential information. They must not include knowledge obtained in violation of a software license or an end-user license agreement (EULA). The `Signed-off-by` line certifies that the contributor can submit the change under the Apache License 2.0.

There is no separate contributor license agreement. The project license is the Apache License 2.0. See [LICENSE](LICENSE).

## 7. Not legal advice

This document is not legal advice. Maintainers should seek counsel before commercialization.
