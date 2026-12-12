"""Every fixture file is named in tests/fixtures/PROVENANCE.md."""

from pathlib import Path

from anygit.provenance import unlisted_fixtures

_FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def test_repository_fixtures_are_listed() -> None:
    assert _FIXTURES.joinpath("PROVENANCE.md").is_file()
    assert unlisted_fixtures(_FIXTURES) == []


def test_unlisted_fixture_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "fixtures"
    nested = root / "kicad"
    nested.mkdir(parents=True)
    (root / "PROVENANCE.md").write_text(
        "| kicad/base.kicad_sch | generated | generated for Anygit tests |\n",
        encoding="utf-8",
    )
    (nested / "base.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    (nested / "extra.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    assert unlisted_fixtures(root) == ["kicad/extra.kicad_sch"]


def test_provenance_match_is_exact_not_substring(tmp_path: Path) -> None:
    root = tmp_path / "fixtures"
    nested = root / "kicad"
    nested.mkdir(parents=True)
    (root / "PROVENANCE.md").write_text(
        "| kicad/base.kicad_sch.bak | generated | x |\n"
        "mentioned kicad/extra.kicad_sch in prose\n",
        encoding="utf-8",
    )
    (nested / "base.kicad_sch").write_text("x\n", encoding="utf-8")
    (nested / "extra.kicad_sch").write_text("x\n", encoding="utf-8")
    assert unlisted_fixtures(root) == [
        "kicad/base.kicad_sch",
        "kicad/extra.kicad_sch",
    ]
