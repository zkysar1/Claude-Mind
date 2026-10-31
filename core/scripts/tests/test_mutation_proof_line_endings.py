"""mutation-proof-test.sh --sabotage-old must change only the sabotaged text ().

The --sabotage-old branch read and wrote the target in Python text mode, so the
whole mutant came back with the platform's line endings: an LF file turned CRLF
on Windows, and a CRLF file turned LF on Linux. A test that reads the target's
BYTES then goes red because of the line endings, not the mutation. That is the
false kill a mutation proof exists to rule out (guard-7127 class).

Each case captures the mutant's exact bytes from inside --test-cmd, which runs
while the target is sabotaged, and compares them with the expected bytes. The
LF cases are the Windows face of the bug and the CRLF cases are the Linux face,
so this file fails on every platform if the text-mode round trip returns.

The multi-line CRLF case pins the other half of the remedy: a sabotage string
written with \\n must still match a CRLF target, as the text-mode read let it.
Opening the file with newline='' and matching raw would lose that, and the run
would fail with "not found" instead of proving anything.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "mutation-proof-test.sh"

# The --test-cmd. Every run (baseline, sabotage, restore) saves the target's
# bytes to snap-<n>.bin, then passes only while the original token is present.
PROBE = (
    b'n=$(cat count 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > count\n'
    b'cp target.txt "snap-$n.bin"\n'
    b"grep -q 'TOKEN_A' target.txt\n"
)

LF = b"one\nTOKEN_A here\nthree\n"
CRLF = b"one\r\nTOKEN_A here\r\nthree\r\n"

# (id, original bytes, --sabotage-old, --sabotage-new, expected mutant bytes)
CASES = [
    ("lf", LF, "TOKEN_A", "TOKEN_B", b"one\nTOKEN_B here\nthree\n"),
    ("crlf", CRLF, "TOKEN_A", "TOKEN_B", b"one\r\nTOKEN_B here\r\nthree\r\n"),
    ("lf-multiline", LF, "TOKEN_A here\nthree", "TOKEN_B here\nTHREE",
     b"one\nTOKEN_B here\nTHREE\n"),
    ("crlf-multiline", CRLF, "TOKEN_A here\nthree", "TOKEN_B here\nTHREE",
     b"one\r\nTOKEN_B here\r\nTHREE\r\n"),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_sabotage_old_changes_only_the_sabotaged_text(tmp_path, case):
    _, original, old, new, expected = case
    (tmp_path / "target.txt").write_bytes(original)
    (tmp_path / "probe.sh").write_bytes(PROBE)
    proc = subprocess.run(
        [BASH, str(SCRIPT),
         "--target", "target.txt", "--workdir", str(tmp_path),
         "--test-cmd", "bash probe.sh",
         "--sabotage-old", old, "--sabotage-new", new],
        capture_output=True, text=True, timeout=180,
    )
    line = proc.stdout[proc.stdout.find("{"):].strip()
    assert line, f"no JSON verdict on stdout; stderr={proc.stderr[-400:]}"
    v = json.loads(line)
    assert v["verdict"] == "PASS", v
    assert v["sabotage_sites"] == 1, v

    snaps = sorted(tmp_path.glob("snap-*.bin"))
    mutants = [s for s in snaps if b"TOKEN_A" not in s.read_bytes()]
    assert len(mutants) == 1, [s.name for s in snaps]
    assert mutants[0].read_bytes() == expected
    # The runs on unmodified code saw the original bytes, and the restore is exact.
    for s in snaps:
        if s not in mutants:
            assert s.read_bytes() == original, s.name
    assert (tmp_path / "target.txt").read_bytes() == original
