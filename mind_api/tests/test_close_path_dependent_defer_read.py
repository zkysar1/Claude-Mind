"""A completed close must not send the daemon a read it can only answer 400 ().

WHAT WAS BROKEN, measured 2026-12-02 on Linux. The close path's "Close-time dependent-defer
recheck" (iteration-close.sh do_verify, status=completed) looked the closed goal's title up with
`_rt.aspirations_read(source=..., active=False)`. That call sends
`GET /v1/aspirations/read?source=<src>` and no selector flag, which the endpoint answers 400
`missing_flag` ("Specify one of: active, active_compact, id, summary, archive,
stepping_stones, meta, blocked"). The shell block swallowed the error twice over (a bare
`except Exception: pass` and `2>/dev/null || true`), so the title was always empty and nothing
on the box looked broken: one 400 row per completed close in the daemon's access log was the
only trace. A served resident's access log held 9 such rows for its 9 closes in 15 minutes (the
nine closes and the nine rows pair one to one, 3.6 to 5.0 s apart), and the run grade counted
them against sidecar health.

WHAT THE REPAIR IS, AND WHAT IT IS NOT. The lookup is removed; it is not made to work. Making it
work (adding active=True to its read, which is what the endpoint's message points to) would turn
the advisory's title-overlap match on for the first time since the daemon-only cutover. Measured
on the 80 most recently completed goals of this box's world queue, that match prints 266
advisory lines: 62 of the 80 closes print at least one, 3.3 per close on average, 14 at most, and
every line is a title overlap (generic words such as independent, member, owner and review drive
them); the exact-id match printed none over the same 80. Of 22 lines sampled from an earlier run
of the measurement, 21 pair goals with unrelated subjects and 1 cannot be judged from its text.
Each line tells the reader to re-probe a defer premise-by-premise now, so the cost is work and not
only context. The exact-id match, which is what has run since the cutover, is unchanged.
The measurement and its harness are under world/audit-reports/g-374-3018/. (A world read is also
48,951,738 bytes and takes 0.8 to 2.4 s here, so a lookup of its own would be a third full read
per close.)

WHAT THIS FILE PROVES, against the REAL bytes at every layer (iteration-close.sh and
close-defer-invalidation.py staged unmodified, the real _rt.py client, the real in-process
daemon and its real access log; only the other close collaborators are stubs):
  1. a completed close leaves NO 400 row on /v1/aspirations/read in the access log;
  2. the same close still prints the exact-id advisory for a defer that cites the closed goal's
     id. This is the positive control for (1), since a run that never reached the recheck would
     pass (1) for free, and it shows the recheck's reads decode and match;
  3. a defer that only shares words with the closed goal's title is not flagged: the close path
     passes no title, so the title-overlap match stays off.

Run: STORAGE_BACKEND=local python -m pytest mind_api/tests/test_close_path_dependent_defer_read.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mind_api.src import lifecycle

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
from _bash_helpers import BASH  # noqa: E402  (guard-580: explicit bash binary)

AGENT = "alpha"
CLOSED = "g-777-1"
EXACT_ID = "g-777-2"
TITLE_ONLY = "g-777-3"
CLOSED_TITLE = "Rotate widget credentials nightly"
EXACT_ID_DEFER = f"blocked until {CLOSED} lands"
TITLE_ONLY_DEFER = "waiting for credentials rotation of the widget service"

STUB_PATHS = """
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"
WORLD_DIR="$PROJECT_ROOT/world"
META_DIR="$PROJECT_ROOT/meta"
AGENT_DIR="$PROJECT_ROOT/agents/alpha"
export PATH="$PROJECT_ROOT/shim:$PATH"
agent_dir() { printf '%s' "$PROJECT_ROOT/agents/$1"; }
"""

STUB_OK = """#!/usr/bin/env bash
cat >/dev/null 2>&1 || true
exit 0
"""

# The never-clobber probe behind do_verify's outcome_note write: an empty record, so
# the close takes its ordinary path. Same shape the sibling close tests stage.
STUB_QUERY = """#!/usr/bin/env bash
printf '[{"id":"%s","goal_id":"%s","outcome_note":""}]\\n' "$QGID" "$QGID"
exit 0
"""

PY_SHIM = """#!/usr/bin/env bash
exec "$PY_REAL" "$@"
"""

STUBBED = (
    "pending-deploys-gate.sh",
    "loop-state-save.sh",
    "aspirations-complete-by.sh",
    "aspirations-update-goal.sh",
    "execution-diary.sh",
    "board-post.sh",
    "team-state-clear-in-flight.sh",
)

# Real bytes, copied unmodified: the script under test, the helpers it sources, the
# daemon client, and the advisory script it calls.
REAL = (
    "iteration-close.sh",
    "_goal-arg-normalize.sh",
    "closure-evidence-write.sh",
    "_python_launcher.sh",
    "_rt.py",
    "close-defer-invalidation.py",
)


def _seed_world(project_root: Path) -> None:
    """One active aspiration holding the closed goal and two pending goals: one whose defer
    cites the closed goal's id, and one whose defer only shares words with the closed goal's
    title (credentials and widget: two significant tokens, no goal id)."""
    row = {
        "id": "asp-777", "title": "Widgets", "status": "active", "priority": "LOW",
        "archived": False,
        "goals": [
            {"id": CLOSED, "title": CLOSED_TITLE, "status": "completed", "recurring": False},
            {"id": EXACT_ID, "title": "Verify widget deploy", "status": "pending",
             "defer_reason": EXACT_ID_DEFER},
            {"id": TITLE_ONLY, "title": "Verify gadget deploy", "status": "pending",
             "defer_reason": TITLE_ONLY_DEFER},
        ],
        "progress": {"completed_goals": 1, "total_goals": 3},
    }
    with (project_root / "world" / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _stage(tmp_path: Path) -> Path:
    core = tmp_path / "core" / "scripts"
    core.mkdir(parents=True)
    for name in REAL:
        (core / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"), encoding="utf-8")
    (core / "_paths.sh").write_text(STUB_PATHS, encoding="utf-8")
    (core / "_platform.sh").write_text("", encoding="utf-8")
    # The close tail stamps the Body's progress through python: another collaborator, so a stub.
    (core / "body_progress.py").write_text("", encoding="utf-8")
    (core / "aspirations-query.sh").write_text(STUB_QUERY, encoding="utf-8")
    for name in STUBBED:
        (core / name).write_text(STUB_OK, encoding="utf-8")
    for f in core.iterdir():
        f.chmod(0o755)
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(PY_SHIM, encoding="utf-8")
    (shim / "python3").chmod(0o755)
    (tmp_path / "agents" / AGENT / "session").mkdir(parents=True)
    (tmp_path / "world").mkdir()
    (tmp_path / "core" / "logs").mkdir(parents=True)
    row = {"id": "asp-777", "goals": [{"id": CLOSED, "status": "completed", "recurring": False}]}
    (tmp_path / "world" / "aspirations.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    return core / "iteration-close.sh"


def _close(running_daemon, tmp_path: Path):
    """Close CLOSED as completed through the staged script; -> (proc, access-log rows)."""
    project_root, _port = running_daemon
    _seed_world(project_root)
    script = _stage(tmp_path / "stage")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "MIND_AGENT": AGENT,
        "PY_REAL": sys.executable,
        "QGID": CLOSED,
        "RT_PORT_FILE": str(lifecycle.port_file(project_root)),
        "STORAGE_BACKEND": "local",
        # A real close gets this from _platform.sh, which is stubbed here. Without it a Windows
        # python writes cp1252 and cannot print the advisory's marker (rb-100144).
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.run(
        [BASH, script.as_posix(), "--phase", "verify", "--goal", CLOSED,
         "--status", "completed", "--source", "world", "--outcome", "routine"],
        capture_output=True, text=True, env=env, timeout=120)
    log = lifecycle.access_log(project_root)
    rows = []
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return proc, rows


def _reads(rows):
    return [r for r in rows if str(r.get("path", "")).split("?")[0] == "/v1/aspirations/read"]


def test_a_completed_close_sends_no_read_the_daemon_answers_400(running_daemon, tmp_path):
    proc, rows = _close(running_daemon, tmp_path)

    assert proc.returncode == 0, f"the staged close failed: {proc.stdout[-600:]} {proc.stderr[-600:]}"
    reads = _reads(rows)
    # Positive control: the close reached the daemon at all. Without it, a harness that
    # never ran the lookup would satisfy the assertion below by having nothing to fail.
    assert any(r.get("status") == 200 for r in reads), (
        f"no read of /v1/aspirations/read answered 200; rows: {[(r.get('path'), r.get('status')) for r in reads]}")
    rejected = [(r.get("path"), r.get("error")) for r in reads if r.get("status") == 400]
    assert rejected == [], f"the close path sent a read the daemon rejected: {rejected}"


def test_a_completed_close_names_a_defer_that_cites_the_closed_goal_id(running_daemon, tmp_path):
    proc, _rows = _close(running_daemon, tmp_path)

    out = proc.stdout + proc.stderr
    assert "DEFER-INVALIDATION ADVISORY" in out, f"no advisory printed: {out[-900:]}"
    assert f"names closed id {CLOSED}" in out, f"the match was not the exact id: {out[-900:]}"
    assert EXACT_ID in out, f"the advisory did not name the deferred goal: {out[-900:]}"


def test_a_completed_close_does_not_flag_a_defer_that_only_shares_title_words(running_daemon, tmp_path):
    # The close path passes no title, so the title-overlap match stays off. Making the old title
    # lookup work (the obvious repair: add active=True to its read) turns that match on, and the
    # module docstring says what it prints. Enable it only with a matcher whose precision was
    # measured, and change this test with it ().
    proc, _rows = _close(running_daemon, tmp_path)

    out = proc.stdout + proc.stderr
    assert TITLE_ONLY not in out, f"a defer that shares only title words was flagged: {out[-900:]}"
    assert "title-token overlap" not in out, f"the title-overlap match ran: {out[-900:]}"
