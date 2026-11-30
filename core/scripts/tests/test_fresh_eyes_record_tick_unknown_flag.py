""" — fresh-eyes-record-tick.sh must REFUSE an unrecognised --flag
instead of silently stamping the default slot.

THE DEFECT THIS PINS. `SLOT_NAME="${1:-last_fresh_eyes_review}"` accepts any
first argument, and the next line coerced a leading `--token` back to the
default slot:

    [[ "$SLOT_NAME" == --* ]] && SLOT_NAME="last_fresh_eyes_review"

That coercion has a legitimate purpose — never bind a flag to the slot
positional — but on its own it turned EVERY unrecognised flag into a REAL
cadence stamp. Measured twice on the same agent/script/slot: `--help`
(2026-08-02) and `--print-current --world-only` (2026-08-04). The prior value
was unrecoverable both times; this WM file has no history.

WHY CASE 2 IS NOT REDUNDANT WITH CASE 1. A `--help` handler alone would have
fixed only the first instance. Write #2 used flags that are not `--help` at
all — they are real flags of the DELEGATE (fresh-eyes-cadence-check.sh) that
this wrapper never parsed. Case 2 is the one that fails against a
`--help`-only fix, so dropping it would leave the recurrence uncovered.

WHY THE POSITIVE CONTROL EXISTS (guard-1220, anti-vacuity). Cases 1-2 assert a
REFUSAL. A script rewritten to refuse everything — including its real call
shape — passes both and is completely broken. Cases 3-5 are the other
direction: the shapes real callers actually use, taken from the live call
sites, must still be accepted. Without them this file would pass against a
one-line `exit 2` at the top of the script.

ISOLATION (g-115-6065): THE DAEMON HOP IS NOW REDIRECTED TO A RECORDING FAKE.
Every case points RT_DIR at a tmp directory whose daemon.port names a fake
daemon started by the `daemon` fixture, and sets RT_NO_AUTOSPAWN=1, so
every request the script makes lands on the fake, never on the live daemon.
BODY_WM_PATH and STORAGE_BACKEND=local stay set but do NOT carry the isolation:
they are read by the process that performs the write, and that process is the
daemon. History of the defect, kept because the old wording was quoted as
evidence and misled an investigation: BOTH GUARDS DIE AT THE DAEMON HOP: the four
ACCEPTED_SHAPES cases run the real script to SUCCESS, and its write goes
`fresh-eyes-record-tick.sh:138` -> `wm-set.sh:75` -> POST /v1/wm/set, whose
request carries only the slot name. The daemon is a separate long-lived
process that never sees this test's environment, so the stamp lands in LIVE
working memory and -- via the --claim shape -- in the shared team-state
store's `shared_cadences` map. MEASURED TWICE ON TWO BOXES: cc-13 2026-09-05
and cc-05 2026-09-10 (canary seeded, single file run, canary gone, both
cadence slots advanced to the live goal count, third sibling untouched, no
ritual run; on cc-05 it additionally overwrote `fired_by: alpha` with `bravo`
and stole alpha's in-flight claim on the fleet-shared tree cadence).

Do NOT re-derive that the env vars alone made this file safe: they never were.
The redirect of RT_DIR is what keeps it off live state, and
test_the_write_lands_on_the_recording_daemon_and_nowhere_else proves it by
observed effect (the fake receives the write). Before that redirect (defect and
restore path: `g-115-6065`) running this file consumed a fresh-eyes review
window silently; the prior wording was quoted as evidence in that goal's
candidate (b) and kept the reproducer out of its own investigation for ~3.5
weeks.

Driving the real .sh through subprocess is deliberate: this is a bug in shell
argument parsing, so a test that imported anything would measure a different
code path than the one that broke (guard-920).
"""

from __future__ import annotations

import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
SCRIPT = SCRIPT_DIR / "fresh-eyes-record-tick.sh"

sys.path.insert(0, str(SCRIPT_DIR))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

# The real call shapes, harvested from the live call sites rather than invented:
#   .claude/skills/fresh-eyes-tree/SKILL.md:587   <script> last_fresh_eyes_tree_review
#   .claude/skills/fresh-eyes-tree/SKILL.md:93    <script> last_fresh_eyes_tree_review --claim
#   felt-sense-checkin                            <script> last_felt_sense_checkin
#   fresh-eyes-review Phase 8                     <script> last_fresh_eyes_review
ACCEPTED_SHAPES = [
    pytest.param(["last_fresh_eyes_review"], id="review-slot"),
    pytest.param(["last_fresh_eyes_tree_review"], id="positional-slot"),
    pytest.param(["last_fresh_eyes_tree_review", "--claim"], id="slot-then-claim"),
]

# : the slot is required and comes first. A bare call used to stamp the
# review's slot, spending its window with no review run.
NO_SLOT_SHAPES = [
    pytest.param([], id="bare-no-args"),
    pytest.param(["--claim"], id="claim-alone"),
    pytest.param(["--claim", "last_fresh_eyes_tree_review"], id="flag-before-slot"),
]

REFUSED_SHAPES = [
    pytest.param(["--help"], id="help-write-1-20260802"),
    pytest.param(["--print-current", "--world-only"], id="delegate-flags-write-2-20260804"),
    pytest.param(["--anything-at-all"], id="arbitrary-unknown-flag"),
    pytest.param(["last_fresh_eyes_tree_review", "--help"], id="slot-then-unknown-flag"),
]


@pytest.fixture
def wm(tmp_path):
    """A throwaway working-memory file, wired in via BODY_WM_PATH."""
    p = tmp_path / "working-memory.yaml"
    p.write_text("slots: {}\n", encoding="utf-8")
    return p


class _FakeDaemon:
    """A recording stand-in for the mind daemon, on a tmp RT_DIR.

    Health answers 200 so rt_is_up passes; every POST is recorded and answered
    with an empty ok body. Nothing here touches a store.
    """

    def __init__(self, rt_dir):
        self.rt_dir = rt_dir
        self.posts = []
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def _reply(self, code=200):
                body = b'{"ok": true}'
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                self._reply(200 if self.path.startswith("/v1/admin/health") else 404)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                outer.posts.append(self.path)
                self._reply(200)

            def log_message(self, *a):  # silence
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        (rt_dir / "daemon.port").write_text(str(self._server.server_address[1]), encoding="utf-8")
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def daemon(tmp_path):
    """The recording fake every run is pointed at ()."""
    rt_dir = tmp_path / "rt"
    rt_dir.mkdir()
    d = _FakeDaemon(rt_dir)
    yield d
    d.close()


def _run(args, wm_path, daemon):
    env = dict(os.environ)
    env["BODY_WM_PATH"] = str(wm_path)
    env["STORAGE_BACKEND"] = "local"  # guard-955: never let a tmp write reach the shared store
    # The guards above die at the daemon hop (guard-2617). The hop is what must be redirected.
    for k in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG"):
        env.pop(k, None)
    env["RT_DIR"] = str(daemon.rt_dir)
    env["RUNTIME_DIR"] = str(daemon.rt_dir)
    env["RT_NO_AUTOSPAWN"] = "1"
    return subprocess.run(
        bash_cmd(SCRIPT, *args),
        capture_output=True, text=True, timeout=180,
        cwd=str(PROJECT_ROOT), env=env,
    )


@pytest.mark.parametrize("args", REFUSED_SHAPES)
def test_unknown_flag_is_refused_without_writing(args, wm, daemon):
    """An unrecognised --flag exits non-zero AND leaves the WM byte-identical."""
    before = wm.read_bytes()
    r = _run(args, wm, daemon)

    assert r.returncode != 0, (
        f"{args} was ACCEPTED (rc=0). Every unrecognised flag used to become a real "
        f"cadence stamp; that is the defect.\nstdout={r.stdout}\nstderr={r.stderr}"
    )
    assert "unknown arg" in r.stderr, (
        f"expected an 'unknown arg' refusal for {args}; got stderr={r.stderr!r}"
    )
    # The load-bearing half: refusing loudly is worthless if it wrote first.
    assert wm.read_bytes() == before, (
        f"{args} MUTATED the working memory despite exiting non-zero — the refusal "
        f"fires after the write, which leaves the defect intact."
    )
    # The tmp WM file never was the write target (the daemon writes). The fake is.
    assert daemon.posts == [], (
        f"{args} was refused but still POSTed to the daemon: {daemon.posts}"
    )


def test_refusal_names_the_offending_flag_not_just_the_first_arg(wm, daemon):
    """The message must name the flag that was rejected.

    `<slot> --help` rejects argv[2], so a message built from "$1" would print the
    slot name and send the reader chasing the wrong argument.
    """
    r = _run(["last_fresh_eyes_tree_review", "--help"], wm, daemon)
    assert r.returncode != 0
    assert "--help" in r.stderr, f"refusal did not name --help; stderr={r.stderr!r}"


@pytest.mark.parametrize("args", ACCEPTED_SHAPES)
def test_real_call_shapes_are_not_refused(args, wm, daemon):
    """POSITIVE CONTROL (guard-1220).

    Without this, a script that unconditionally `exit 2`s at the top passes every
    refusal case above. These are the shapes live callers actually use, so any of
    them being refused is a production breakage.

    Asserted at the ARG-PARSE boundary rather than on a successful write: the
    stamp path calls the cadence-check delegate for a live goal count, so a
    daemon-less environment legitimately fails LATER with a different error. That
    is not this fix's concern, and coupling to it would make the control flaky.
    A refusal is identified positively by its own marker, never by rc alone.
    """
    r = _run(args, wm, daemon)
    assert "unknown arg" not in r.stderr, (
        f"real call shape {args} was REFUSED as an unknown flag — this breaks live "
        f"callers.\nstderr={r.stderr}"
    )
    assert r.returncode != 2, (
        f"real call shape {args} exited with the usage code 2.\nstderr={r.stderr}"
    )


@pytest.mark.parametrize("args", NO_SLOT_SHAPES)
def test_a_call_without_a_leading_slot_is_refused_without_writing(args, wm, daemon):
    """No default slot, and a flag is never bound as one ().

    The `--claim` rows also hold the older footgun shut: a WM slot literally
    named "--claim" must never be stamped.
    """
    before = wm.read_bytes()
    r = _run(args, wm, daemon)
    assert r.returncode == 2, f"{args}: rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    assert "missing <wm-slot-name>" in r.stderr, r.stderr
    assert wm.read_bytes() == before
    assert daemon.posts == [], f"{args} was refused but POSTed: {daemon.posts}"


def test_the_write_lands_on_the_recording_daemon_and_nowhere_else(wm, daemon):
    """: the observed-effect proof that the daemon hop is redirected.

    The tmp WM file was never what this script writes (the daemon does), so a
    green test over it proves nothing about live state. Here the --claim shape
    runs the real script to its write, and the write must ARRIVE at the fake
    daemon on the tmp RT_DIR. If the hop were not redirected the request would go
    to whatever daemon the box runs and this fake would see nothing: so the
    assertion fails exactly when the isolation is lost, and it is the positive
    control for the 'refused shapes POST nothing' assertion above.
    """
    # Only the tree slot is team-aware: --claim on the default slot writes nothing.
    r = _run(["last_fresh_eyes_tree_review", "--claim"], wm, daemon)
    assert "unknown arg" not in r.stderr, r.stderr
    assert any("/v1/team-state/update" in p for p in daemon.posts), (
        f"the claim write did not reach the recording daemon, so the daemon hop is "
        f"NOT redirected and this file can write live state.\nposts={daemon.posts}\n"
        f"stdout={r.stdout}\nstderr={r.stderr}"
    )
