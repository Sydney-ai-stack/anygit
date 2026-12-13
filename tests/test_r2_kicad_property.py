"""Compare the driver and Git against independently generated KiCad sheets."""

import random
import subprocess
from pathlib import Path

import pytest

from anygit.adapter import Adapter
from anygit.cli import run


def _sheet(order: list[int], edits: dict[str, str]) -> bytes:
    blocks = [
        "(kicad_sch",
        "  (lib_symbols",
        f'    (symbol "Device:R" (property "Value" "{edits.get("library", "R")}"))',
        '    (symbol "Device:C"))',
        f'  (wire (pts (xy 0 0) (xy {edits.get("wire", "10")} 0)))',
        f'  (label "{edits.get("label", "NET")}" (at 0 0 0))',
    ]
    for n in order:
        ref = edits.get(f"ref{n}", f"R{n}")
        blocks.append(f'''  (symbol
    (lib_id "Device:{edits.get(f"lib{n}", "R")}")
    (at {n * 10} 10 0)
    (unit 1)
    (in_bom {edits.get(f"bom{n}", "yes")})
    (on_board yes)
    (uuid "00000000-0000-0000-0000-{n:012d}")
    (property "Reference" "{ref}")
    (property "Value" "{edits.get(f"value{n}", "10k")}"
      (at 10 10 0))
    (property "Footprint" "{edits.get(f"fp{n}", "R_0603")}")
    (property "Datasheet" "~")
    (instances (project "demo" (path "/" (reference "{ref}") (unit 1)))))''')
    return ("\n".join(blocks) + "\n)\n").encode()


def _case(rng: random.Random, reorder: bool) -> tuple[bytes, bytes, bytes, bytes | None]:
    order = list(range(1, rng.randint(3, 6)))
    rng.shuffle(order)
    i, j = rng.sample(order, 2)
    left_order = order.copy()
    conflict = False
    if reorder:
        a, b = order.index(i), order.index(j)
        left_order[a], left_order[b] = j, i
        left, right = {}, {f"bom{rng.choice(order)}": "no"}
    else:
        # Disjoint edits can be applied independently to the source model.
        left, right = rng.sample([
            {"wire": str(rng.randint(11, 99))},
            {"library": "Resistor"},
            {"label": f"NET{j}"},
            {f"value{i}": f"{rng.randint(11, 99)}k"},
            {f"fp{j}": "R_0805"},
            {f"bom{i}": "no"},
            {f"ref{j}": "R99"},
        ], 2)
        # Some individually valid edits are incompatible even when Git is clean.
        if rng.random() < 0.25:
            conflict = True
            left, right = rng.choice([
                ({f"ref{i}": "R99"}, {f"ref{j}": "R99"}),
                ({f"lib{i}": "C", f"ref{i}": f"C{i}", f"value{i}": "100n"},
                 {f"fp{i}": "R_0805"}),
                ({f"value{i}": "22k"}, {f"value{i}": "47k"}),
            ])
    ours, theirs = _sheet(left_order, left), _sheet(order, right)
    if rng.choice([True, False]):
        ours, theirs = theirs, ours
    expected = None if conflict else _sheet(left_order, left | right)
    return _sheet(order, {}), ours, theirs, expected


@pytest.mark.parametrize("reorder", [
    False,
    pytest.param(True, marks=pytest.mark.skipif(
        not hasattr(Adapter, "identity_blocks"), reason="needs core round-2"
    )),
])
def test_random_concurrent_edits(tmp_path: Path, reorder: bool) -> None:
    rng = random.Random(20261212)
    ancestor, current, other = (tmp_path / name for name in ("base", "ours", "theirs"))
    false_clean, over_conflict = [], []
    git_correct = 0
    total = 24 if reorder else 120
    for case in range(total):
        base, ours, theirs, expected = _case(rng, reorder)
        ancestor.write_bytes(base)
        current.write_bytes(ours)
        other.write_bytes(theirs)
        git = subprocess.run(
            ["git", "merge-file", "-p", current, ancestor, other], capture_output=True
        )
        assert 0 <= git.returncode <= 127, git.stderr
        status = run([
            "merge-driver", "--format", "kicad_sch", "--",
            str(ancestor), str(current), str(other), "random.kicad_sch",
        ])
        assert status in (0, 1)
        if status == 0 and current.read_bytes() != expected:
            false_clean.append(case)
        if git.returncode == 0 and git.stdout == expected:
            git_correct += 1
            if status == 1:
                over_conflict.append(case)

    print(f"{len(false_clean)}/{total} false clean, "
          f"{len(over_conflict)}/{git_correct} over-conflicts")
    assert not false_clean, false_clean
    assert len(over_conflict) < 0.02 * git_correct, (over_conflict, git_correct)
