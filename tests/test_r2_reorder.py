"""Keep hidden fields with their XML or INI component in real Git merges."""

from pathlib import Path

import pytest

from anygit.declarative import DeclarativeAdapter, Spec
from r2_git import install_adapter, merge


XML = DeclarativeAdapter(
    Spec("xmlparts", (".parts.xml",), "xml", "part", "ref", ("value",))
)
INI = DeclarativeAdapter(
    Spec("iniparts", (".parts.ini",), "ini", "section", "ref", ("value",))
)


@pytest.mark.parametrize("container", ["xml", "ini"])
@pytest.mark.parametrize("reverse", [False, True])
def test_git_reorder_cannot_move_export_flag(
    git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    container: str,
    reverse: bool,
) -> None:
    install_adapter(tmp_path, monkeypatch, f"test_r2_reorder:{container.upper()}")
    if container == "xml":
        part = b'<part ref="R1">\n<value>10k</value>\n<export>yes</export>\n</part>\n'
        header, footer = b"<parts>\n", b"</parts>\n"
    else:
        part = b"[R1]\nvalue=10k\nexport=yes\nmodel=ABC\n"
        header = footer = b""

    second = part.replace(b"R1", b"R2")
    base = header + part + second + footer
    reordered = header + second + part + footer
    edited = base.replace(b"yes", b"no", 1)
    ours, theirs = (edited, reordered) if reverse else (reordered, edited)
    # Git's line merge applies R1's export setting to the first row, now R2.
    data = merge(git_repo, f"bom.parts.{container}", base, ours, theirs, status=1)
    assert data.startswith(b"<<<<<<< ours\n" + ours)
    assert data.endswith(theirs + b">>>>>>> theirs\n")
