"""DCO message checks for new commits."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _checker():
    path = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "check_dco.py"
    spec = importlib.util.spec_from_file_location("check_dco", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_signoff_is_required_and_extra_trailers_fail() -> None:
    checker = _checker()
    signed = "Keep wiring local.\n\nSigned-off-by: Anygit CI <anygit-ci@example.com>\n"
    assert checker.message_problems(signed) == []
    assert checker.message_problems("Keep wiring local.\n") == ["missing Signed-off-by"]
    assert any(
        "co-authored-by" in problem
        for problem in checker.message_problems(
            signed + "Co-authored-by: Someone <someone@example.com>\n"
        )
    )
    assert checker.has_signoff("Signed-off-by: \n") is False


def test_parse_log_splits_commit_bodies() -> None:
    checker = _checker()
    text = "aaa\x1eone line\n\nSigned-off-by: Anygit CI <anygit-ci@example.com>\x1ebbb\x1eno trailer\x1e"
    parsed = checker.parse_log(text)
    assert parsed[0][0] == "aaa"
    assert "Signed-off-by:" in parsed[0][1]
    assert parsed[1] == ("bbb", "no trailer")
