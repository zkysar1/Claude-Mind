"""encode-readback.sh maps per-node backend-cat verdicts to one exit code ( part c).

The script is copied into a throwaway tree beside stubs for everything it calls, so the
exit-code mapping is exercised without a store. A live own-cloud run (8 nodes, all IN-SYNC) is
the positive control for the real probe; these tests pin the mapping and the settle re-probe.
Stub backend-cat reads a per-node queue file of exit codes, one per call, default 0.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

REAL = Path(__file__).resolve().parents[1] / "encode-readback.sh"

STUB_BACKEND = """#!/usr/bin/env bash
f="$STUB_Q/$(basename "$2")"
if [ -s "$f" ]; then rc=$(head -n1 "$f"); tail -n +2 "$f" > "$f.n"; mv "$f.n" "$f"; exit "$rc"; fi
exit 0
"""
STUB_LIST = """import os, sys
rc = int(os.environ.get("STUB_LIST_RC", "0"))
if rc == 0:
    print(os.environ.get("STUB_NODES", ""))
sys.exit(rc)
"""


def _tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(REAL, scripts / "encode-readback.sh")
    (scripts / "_paths.sh").write_text("")
    (scripts / "owncloud-flush.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (scripts / "session-binding-read.sh").write_text("#!/usr/bin/env bash\necho 2026-01-01T00:00:00\n")
    (scripts / "backend-cat.sh").write_text(STUB_BACKEND)
    (scripts / "tree-edit-since.py").write_text(STUB_LIST)
    q = tmp_path / "q"
    q.mkdir()
    return scripts / "encode-readback.sh", q


def _run(tmp_path, nodes, queues=None, list_rc=0, *args):
    script, q = _tree(tmp_path)
    for name, codes in (queues or {}).items():
        (q / name).write_text("\n".join(str(c) for c in codes) + "\n")
    env = {**os.environ, "STUB_Q": q.as_posix(), "STUB_NODES": "\n".join(nodes), "STUB_LIST_RC": str(list_rc)}
    return subprocess.run([BASH, script.as_posix(), "--settle", "0", *args], capture_output=True, text=True, env=env)


def test_nothing_encoded_is_exit_0(tmp_path):
    r = _run(tmp_path, [], list_rc=1)
    assert r.returncode == 0 and "nothing to read back" in r.stdout


def test_all_in_sync_is_exit_0(tmp_path):
    r = _run(tmp_path, ["a/n1.md", "b/n2.md"])
    assert r.returncode == 0
    assert r.stdout.count("IN-SYNC") == 2 and "2 in-sync" in r.stdout


def test_a_drift_is_exit_3_and_names_the_node(tmp_path):
    r = _run(tmp_path, ["a/n1.md", "b/n2.md"], {"n2.md": [3, 3]})
    assert r.returncode == 3
    assert "DRIFT           b/n2.md" in r.stdout and "DO NOT print ENCODED" in r.stderr


def test_drift_that_clears_on_the_reprobe_is_converged(tmp_path):
    r = _run(tmp_path, ["a/n1.md"], {"n1.md": [3, 0]})
    assert r.returncode == 0 and "CONVERGED" in r.stdout


def test_indeterminate_is_exit_4_not_a_pass(tmp_path):
    r = _run(tmp_path, ["a/n1.md"], {"n1.md": [4]})
    assert r.returncode == 4 and "INDETERMINATE" in r.stdout


def test_drift_outranks_indeterminate(tmp_path):
    r = _run(tmp_path, ["a/n1.md", "b/n2.md"], {"n1.md": [4], "n2.md": [3, 3]})
    assert r.returncode == 3


def test_a_failed_attribution_step_is_exit_2_not_a_clean_zero(tmp_path):
    r = _run(tmp_path, [], list_rc=2)
    assert r.returncode == 2 and "did not run" in r.stderr


def test_bad_settle_is_refused(tmp_path):
    script, _ = _tree(tmp_path)
    r = subprocess.run([BASH, script.as_posix(), "--settle", "x"], capture_output=True, text=True)
    assert r.returncode == 2
