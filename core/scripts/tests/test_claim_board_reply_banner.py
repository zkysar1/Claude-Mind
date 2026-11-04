"""A landed claim prints the board-reply banner, end to end ().

WHAT IS PINNED. aspirations-claim.sh pipes the claim response into
`board-triage.sh claim-replies --goal-file -` and lets its output through on
STDERR. test_board_triage.py runs the engine in-process and pins the call site as
text; this file runs the REAL claim wrapper and the REAL board_triage.main() on a
reply shaped like the one the filing quotes (a peer's finding whose only tag is a
from: tag, answering an ask this agent posted), so the join from a claimed goal to
the board reply waiting on it is shown through the path a worker actually takes.

HARNESS. test_claim_closed_pipe_effects.py's tree (its `_tree` is imported, not
copied: a second copy of its stub set would drift): the real wrapper beside the
real helpers it sources, a stub _runtime.sh whose rt_call answers the claim, and
stub effect scripts. The one addition is board-triage.sh, a shim that runs the
real board_triage.main() with the board read replaced by a fixture file. Only the
board read is faked: the addressing, the exclusions and the banner text are the
shipped code.

CONTROLS. The same claim through a wrapper with the call deleted prints no banner
and reads no board (sensitivity: the first test is not passing on something
else). A reply to a post of ANOTHER agent's, a reply this agent wrote itself and a
reply the record already names are on the same fixture board and are not listed
(negative controls). A record that names no ask of this agent's reads no board.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_closed_pipe_effects import CLAIM, GOAL, LAUNCHER, _tree  # noqa: E402

REAL_SCRIPTS = SCRIPT_DIR.parent

ASK = "msg-20261102-110244-alpha-464"          # an ask alpha posted
OTHER_ASK = "msg-20261102-110244-bravo-464"    # the same sequence number, another agent
CARRIED = "msg-20261102-125955-omni-522"       # a reply the goal record already names
REPLY = "msg-20261102-151842-omni-624"         # the reply the record does not name
NOTE = ("U1 posted the ask {} (batch b1) and waits on the peer. The first reply, "
        "{}, is noted below. See also {}.".format(ASK, CARRIED, OTHER_ASK))

BANNER = "BOARD REPLIES TO THIS GOAL'S ASKS"

# Runs the real engine; only the board read is replaced, and each call is logged.
SHIM_PY = textwrap.dedent("""\
    import json, os, sys
    sys.path.insert(0, @REAL@)
    import board_triage

    with open(os.environ["FIXTURE_BOARD"], encoding="utf-8") as fh:
        POSTS = json.load(fh)

    def fixture_read(channel, since_hours, unhandled_only=False):
        with open(os.path.join(os.environ["LOG_DIR"], "board-read"), "a",
                  encoding="utf-8") as fh:
            fh.write(json.dumps([channel, since_hours, bool(unhandled_only)]) + "\\n")
        return POSTS

    board_triage._board_read = fixture_read
    sys.argv = ["board_triage.py"] + sys.argv[1:]
    board_triage.main()
    """)

SHIM_SH = '#!/usr/bin/env bash\nexec $STUB_LAUNCHER "$(dirname "$0")/fixture_board_triage.py" "$@"\n'
FAILING_SHIM_SH = "#!/usr/bin/env bash\ncat >/dev/null\nexit 7\n"

_CALL_RE = re.compile(
    r'^[ \t]*printf \'%s\' "\$response" \\\n'
    r'[ \t]*\| MIND_AGENT="\$agent" bash "\$CORE_ROOT/scripts/board-triage\.sh" '
    r'claim-replies --goal-file - \\\n'
    r'[ \t]*>&2 \|\| true\n', re.M)


def _post(msg_id, author, reply_to, stamp, tags=None):
    """A reply shaped like the filing's: type finding, a from: tag only, no
    requires_action_by, and a first line that addresses nobody."""
    return {"id": msg_id, "author": author, "type": "finding",
            "text": "The per-batch ruling follows.",
            "tags": tags if tags is not None else ["from:{}@peer-env".format(author)],
            "reply_to": reply_to, "timestamp": stamp, "channel": "coordination"}


BOARD = [
    _post(REPLY, "omni", ASK, "2026-11-02T15:18:42"),
    _post(CARRIED, "omni", ASK, "2026-11-02T12:59:55"),
    _post("msg-20261102-153000-omni-700", "omni", OTHER_ASK, "2026-11-02T15:30:00"),
    _post("msg-20261102-153500-alpha-701", "alpha", ASK, "2026-11-02T15:35:00"),
]


def _without_the_call(text: str) -> str:
    out, n = _CALL_RE.subn("", text)
    assert n == 1, "expected the one banner call, removed {}: update this harness".format(n)
    return out


def _claim(tmp_path: Path, *, note: str = NOTE, posts=None, text: str | None = None,
           failing_shim: bool = False):
    """Run one claim of GOAL through the real wrapper. -> (proc, logs dir)."""
    wrapper = _tree(tmp_path, text if text is not None else CLAIM.read_text(encoding="utf-8"))
    scripts = wrapper.parent
    (scripts / "fixture_board_triage.py").write_text(
        SHIM_PY.replace("@REAL@", repr(str(REAL_SCRIPTS))), encoding="utf-8", newline="")
    shim = scripts / "board-triage.sh"
    shim.write_text(FAILING_SHIM_SH if failing_shim else SHIM_SH, encoding="utf-8", newline="")
    chk = subprocess.run([BASH, "-n", str(shim)], capture_output=True, text=True, timeout=60)
    assert chk.returncode == 0, "the shim does not parse: {}".format(chk.stderr)

    logs = tmp_path / "logs"
    logs.mkdir()
    board = tmp_path / "board.json"
    board.write_text(json.dumps(BOARD if posts is None else posts), encoding="utf-8")
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"ok": True, "goal": {
        "id": GOAL, "title": "T", "claimed_by": "alpha", "progress_note": note}}),
        encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha",
        "STORAGE_BACKEND": "local",
        "STUB_LAUNCHER": LAUNCHER,
        "STUB_REPLY": str(reply),
        "STUB_FIRST_RC": "",
        "STUB_COUNT": str(tmp_path / "calls"),
        "LOG_DIR": str(logs),
        "PULL_PAD": "0",
        "FIXTURE_BOARD": str(board),
    })
    proc = subprocess.run([BASH, str(wrapper), GOAL], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path), env=env)
    return proc, logs


def _board_reads(logs: Path) -> list:
    path = logs / "board-read"
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


class TestTheBannerThroughTheRealClaim:

    def test_a_reply_to_an_ask_the_record_names_is_printed_on_stderr(self, tmp_path):
        proc, logs = _claim(tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert BANNER in proc.stderr
        assert REPLY in proc.stderr and ASK in proc.stderr
        assert _board_reads(logs) == [["coordination", 72, True]]

    def test_stdout_stays_the_goal_json_alone(self, tmp_path):
        proc, _logs = _claim(tmp_path)
        goal = json.loads(proc.stdout)
        assert (goal["id"], goal["claimed_by"]) == (GOAL, "alpha")
        assert BANNER not in proc.stdout

    @pytest.mark.parametrize("not_listed,why", [
        ("msg-20261102-153000-omni-700", "a reply to a post of another agent's"),
        ("msg-20261102-153500-alpha-701", "a reply this agent wrote itself"),
        (CARRIED, "a reply the goal record already names"),
    ])
    def test_the_negative_controls_on_the_same_board_are_not_listed(
            self, tmp_path, not_listed, why):
        proc, _logs = _claim(tmp_path)
        assert BANNER in proc.stderr, "the positive control must list the reply"
        assert not_listed not in proc.stderr, why

    def test_a_record_naming_no_ask_of_this_agents_prints_nothing_and_reads_no_board(
            self, tmp_path):
        proc, logs = _claim(tmp_path, note="waiting on {} only".format(OTHER_ASK))
        assert proc.returncode == 0, proc.stderr
        assert BANNER not in proc.stderr
        assert _board_reads(logs) == []

    def test_a_board_without_a_reply_to_the_ask_prints_nothing(self, tmp_path):
        proc, logs = _claim(tmp_path, posts=[])
        assert proc.returncode == 0, proc.stderr
        assert BANNER not in proc.stderr
        assert len(_board_reads(logs)) == 1, "it did read: the silence is a measurement"


class TestAFailingBannerNeverFailsTheClaim:

    def test_the_claim_lands_with_its_json_and_every_effect(self, tmp_path):
        proc, logs = _claim(tmp_path, failing_shim=True)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL
        for name in ("checkpoint", "row", "diary"):
            assert (logs / name).exists(), "{} was not written after a failing banner".format(name)


class TestSensitivity:

    def test_the_wrapper_without_the_call_prints_no_banner_and_reads_no_board(self, tmp_path):
        text = _without_the_call(CLAIM.read_text(encoding="utf-8"))
        proc, logs = _claim(tmp_path, text=text)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL
        assert BANNER not in proc.stderr
        assert _board_reads(logs) == []
