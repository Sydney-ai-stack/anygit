"""Compare the LTspice driver and plain Git against independently composed edits."""

import random
import subprocess
from pathlib import Path

from anygit.adapters.ltspice import ADAPTER
from anygit.cli import _merge_bytes


def _sheet(size: int, edits: dict[tuple[int, str], int]) -> bytes:
    lines = ["Version 4", "SHEET 1 880 680"]
    for i in range(1, size + 1):
        x = 128 * i
        start = 80 - 16 * edits.get((i, "wire"), 0)
        lines.append(f"WIRE {x} {start} {x} 128")
        lines.append(f"TEXT {x} 320 Left 2 !.param p{i}={edits.get((i, 'text'), 0)}")
        name = edits.get((i, "name"), i)
        if name == 0:  # Delete just the SYMBOL block.
            continue
        pos = x + 16 * edits.get((i, "move"), 0)
        lines.extend(
            [
                f"SYMBOL res {pos} 128 R0",
                "WINDOW 0 36 40 Left 2",
                f"SYMATTR InstName R{name}",
                f"SYMATTR Value {i + edits.get((i, 'value'), 0)}k",
                f"SYMATTR SpiceModel M{edits.get((i, 'model'), 0)}",
                f"SYMATTR SpiceLine tol={1 + edits.get((i, 'tol'), 0)}%",
            ]
        )
    return ("\n".join(lines) + "\n").encode()


def test_seeded_ltspice_merges_against_git(tmp_path: Path) -> None:
    rng = random.Random(0x38DB767)
    trials = 200
    clean = correct_git = over_conflicts = 0
    false_clean = []
    for trial in range(trials):
        size = rng.randint(2, 5)
        if rng.random() < 0.1:
            # Make competing edits to the last component's identity at EOF.
            a, b = rng.sample([0, 90, 91], 2)
            left, right = {(size, "name"): a}, {(size, "name"): b}
        else:
            sites = [
                (i, kind)
                for i in range(1, size + 1)
                for kind in ("wire", "text", "move", "value", "model", "tol")
            ]
            left = dict.fromkeys(rng.sample(sites, rng.randint(1, 2)), 1)
            right = dict.fromkeys(rng.sample(sites, rng.randint(1, 2)), 2)

        # Shared sites always have divergent values. Disjoint sites compose
        # even when Git can't separate the edits into different hunks.
        expected = None if left.keys() & right.keys() else _sheet(size, left | right)
        base, ours, theirs = (_sheet(size, edits) for edits in ({}, left, right))
        for name, data in (("base", base), ("ours", ours), ("theirs", theirs)):
            (tmp_path / name).write_bytes(data)
        git = subprocess.run(
            ["git", "merge-file", "-p", "ours", "base", "theirs"],
            cwd=tmp_path,
            capture_output=True,
        )
        assert 0 <= git.returncode <= 127, git.stderr
        result, status = _merge_bytes(ADAPTER, "sheet.asc", base, ours, theirs)
        assert status in (0, 1)
        if status == 0:
            clean += 1
            if result != expected:
                false_clean.append((trial, size, left, right))
        if git.returncode == 0 and git.stdout == expected:
            correct_git += 1
            over_conflicts += status

    print(
        f"{len(false_clean)}/{clean} false clean, "
        f"{over_conflicts}/{correct_git} over-conflicts"
    )
    assert not false_clean, false_clean
    assert correct_git > trials // 2
    assert over_conflicts / correct_git < 0.05
