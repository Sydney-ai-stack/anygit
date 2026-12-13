"""Unresolved virtual bases must not make either reverted tip look unchanged."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

from anygit.declarative import DeclarativeAdapter, Spec
from r2_git import git, install_adapter, setup


XML = DeclarativeAdapter(
    Spec("parts_xml", (".parts.xml",), "xml", "part", "ref", ("value", "tolerance"))
)
ZIP = DeclarativeAdapter(
    Spec("parts_zip", (".parts.zip",), "zip-xml", "part", "ref", ("value", "tolerance"))
)


def _merge_reverts(
    path: Path, base: bytes, a: bytes, b: bytes, both: bytes, *, conflict: bool
) -> None:
    repo = path.parent

    def commit(data: bytes, message: str) -> None:
        path.write_bytes(data)
        git(repo, "add", path.name)
        git(repo, "commit", "-m", message)

    setup(repo, path.name, base)
    git(repo, "checkout", "-b", "A")
    commit(a, "change value")
    git(repo, "checkout", "-b", "B", "HEAD^")
    commit(b, "change tolerance")
    for tip, side, other, revert in (("left", "A", "B", a), ("right", "B", "A", b)):
        git(repo, "checkout", "-b", tip, side)
        git(repo, "merge", "--no-edit", other, status=int(conflict))
        if conflict:
            commit(both, "resolve with both changes")
        else:
            assert path.read_bytes() == both
        commit(revert, "revert incoming change")

    assert len(git(repo, "merge-base", "--all", "left", "right").splitlines()) == 2
    git(repo, "checkout", "left")
    git(repo, "merge", "--no-edit", "right", status=int(conflict))


def test_utf16_xml_criss_cross_preserves_disjoint_reverts(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_binary_criss:XML")
    path = git_repo / "bom.parts.xml"

    def document(value: str, tolerance: str) -> bytes:
        xml = (
            f'<bom>\n<part ref="R1">\n<value>{value}</value>\n<model>X</model>\n'
            f"<tolerance>{tolerance}</tolerance>\n</part>\n</bom>\n"
        )
        return xml.encode("utf-16")

    base = document("10k", "1%")
    a, b = document("4.7k", "1%"), document("10k", "5%")
    _merge_reverts(path, base, a, b, document("4.7k", "5%"), conflict=False)
    assert path.read_bytes() == base


@pytest.mark.parametrize("container", ["zip", "xml"], ids=["zip-xml", "utf16-xml"])
def test_unresolved_virtual_base_cannot_discard_reverts(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, container: str
) -> None:
    install_adapter(tmp_path, monkeypatch, f"test_r2_binary_criss:{container.upper()}")
    path = git_repo / f"bom.parts.{container}"

    def document(value: str, tolerance: str) -> bytes:
        xml = f'<bom><part ref="R1" value="{value}" tolerance="{tolerance}"/></bom>\n'
        if container == "xml":
            return xml.encode("utf-16")
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            # Fixed timestamp makes the revert byte-identical to the tip.
            archive.writestr(ZipInfo("model.xml"), xml)
        return buffer.getvalue()

    base = document("10k", "1%")
    a, b = document("4.7k", "1%"), document("10k", "5%")
    _merge_reverts(path, base, a, b, document("4.7k", "5%"), conflict=True)
    stages = git(git_repo, "ls-files", "-u").splitlines()
    assert len(stages) == 3
    assert len({row.split()[1] for row in stages}) == 3
    if container == "zip":
        assert path.read_bytes() == a
    else:
        assert path.read_bytes().decode("utf-16") == (
            "<<<<<<< ours\n" + a.decode("utf-16")
            + "=======\n" + b.decode("utf-16") + ">>>>>>> theirs\n"
        )
