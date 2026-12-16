"""test_record_echo_digest.py -- .

WHAT BROKE. Every goal store write a close makes prints the whole goal record as
indent=2 JSON when it succeeds, and iteration-close.sh let up to seven of them into
its output: measured 2026-11-28 on worker Bodies, 90-98% of a landed close's output.
Past the tool-output cap the caller saw only the first ~2,000 characters, so the
CLOSE LANDED / NEXT line at the end of the close never reached it.

WHAT IS PINNED. (1) record_echo_digest.py removes a top-level goal record and
nothing else; (2) iteration-close.sh's _write_digest prints the digest when the
write succeeds, keeps the write's exit code and stderr, and prints the write's stdout
when it fails; (3) no store write in do_verify that echoes the record is called bare;
(4) closure-evidence-write.sh prints its write's warnings without the record.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from _bash_helpers import BASH  # rb-1472: bin-first, clean-PATH-safe

SCRIPTS = Path(__file__).resolve().parent.parent
DIGEST = SCRIPTS / "record_echo_digest.py"
ITERATION_CLOSE = SCRIPTS / "iteration-close.sh"
HELPER = SCRIPTS / "closure-evidence-write.sh"

GID = "g-777-02"
BODY = "D" * 3000  # a description long enough that its absence is unmistakable


def _record(status="completed", **extra):
    rec = {"id": GID, "goal_id": GID, "status": status, "description": BODY,
           "verification": {"outcomes": ["one", "two"], "checks": []},
           "nested": {"a": {"b": [1, 2]}}}
    rec.update(extra)
    return rec


def _echo(record):
    """The record exactly as aspirations-update-goal.sh prints it on success."""
    return json.dumps(record, indent=2, ensure_ascii=False)


def _digest(text, *args):
    proc = subprocess.run([sys.executable, str(DIGEST), *args], input=text.encode("utf-8"),
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return proc.stdout.decode("utf-8")


# --- (1) the digest -------------------------------------------------------------


class TestDigest:

    def test_a_goal_record_becomes_one_line_naming_its_status(self):
        text = "warning: the daemon build is older than the client\n" + _echo(_record()) + "\n"
        assert BODY in text  # positive control: the fixture carries the record
        out = _digest(text, "--label", "[x] status write:", "--expect-status", "completed")
        assert BODY[:100] not in out, "the goal record was printed"
        assert "warning: the daemon build is older than the client" in out, "a warning was dropped"
        last = out.rstrip("\n").splitlines()[-1]
        assert last.startswith(f"[x] status write: {GID} status=completed (goal record not shown: "), last

    def test_a_status_other_than_the_one_written_is_a_warning(self):
        out = _digest(_echo(_record(status="pending")) + "\n",
                      "--label", "[x]", "--expect-status", "completed")
        assert "WARNING" in out and "status=pending" in out and "status=completed" in out, out
        assert BODY[:100] not in out

    def test_without_an_expected_status_a_record_prints_nothing(self):
        out = _digest("note one\n" + _echo(_record()) + "\nnote two\n", "--label", "[x]")
        assert out == "note one\nnote two\n", repr(out)

    def test_an_object_that_is_not_a_goal_record_is_kept(self):
        text = _echo({"ok": True, "updated": 3}) + "\n"
        assert _digest(text, "--label", "[x]", "--expect-status", "completed") == text

    def test_braces_that_do_not_parse_are_kept(self):
        text = "{\n  not json at all\n}\n"
        assert _digest(text, "--label", "[x]", "--expect-status", "completed") == text

    def test_every_record_is_removed_and_the_lines_between_are_kept(self):
        text = _echo(_record()) + "\nbetween\n" + _echo(_record()) + "\n"
        out = _digest(text, "--label", "[x]", "--expect-status", "completed")
        lines = out.rstrip("\n").splitlines()
        assert lines[0] == "between", lines
        assert len(lines) == 3 and all(ln.startswith(f"[x] {GID} status=completed") for ln in lines[1:]), lines

    def test_non_ascii_text_survives(self):
        out = _digest("Ünïcode warning\n" + _echo(_record(title="Café")) + "\n", "--label", "[x]")
        assert out == "Ünïcode warning\n", repr(out)

    def test_a_record_echoed_with_crlf_line_ends_is_removed(self):
        # A native Windows python prints with CRLF, so the opening line reads "{\r". Spelled out
        # here so that a Linux run holds the same contract.
        text = ("warning: one\n" + _echo(_record()) + "\n").replace("\n", "\r\n")
        assert BODY in text  # positive control: the fixture carries the record
        out = _digest(text, "--label", "[x]", "--expect-status", "completed")
        assert BODY[:100] not in out, "the goal record was printed"
        assert "warning: one" in out and f"{GID} status=completed" in out, repr(out[:400])

    def test_empty_input_prints_nothing(self):
        assert _digest("", "--label", "[x]", "--expect-status", "completed") == ""


# --- (2) _write_digest in iteration-close.sh --------------------------------------


def _function(name):
    text = ITERATION_CLOSE.read_text(encoding="utf-8")
    return f"{name}() {{" + text.split(f"\n{name}() {{", 1)[1].split("\n}", 1)[0] + "\n}\n"


def _harness(tmp_path, stub_body, call):
    """Run `call` under the close's own shell options with _write_digest defined."""
    rec = tmp_path / "record.json"
    rec.write_text(_echo(_record()) + "\n", encoding="utf-8")
    stub = tmp_path / "write.sh"
    stub.write_text("#!/usr/bin/env bash\n" + stub_body.replace("RECORD", shlex.quote(rec.as_posix())),
                    encoding="utf-8")
    script = tmp_path / "harness.sh"
    script.write_text(
        "set -euo pipefail\n"
        f"SCRIPT_DIR={shlex.quote(SCRIPTS.as_posix())}\n"
        "_winpath() { printf '%s' \"$1\"; }\n"
        + _function("_write_digest")
        + call.replace("STUB", shlex.quote(stub.as_posix())) + "\n"
        "echo AFTER-THE-CALL\n",
        encoding="utf-8")
    return subprocess.run([BASH, script.as_posix()], capture_output=True, text=True,
                          env=dict(os.environ), timeout=120)


class TestWriteDigest:

    def test_a_landed_write_prints_the_digest_not_the_record(self, tmp_path):
        proc = _harness(tmp_path, "cat RECORD\n",
                        '_write_digest "[t] status write:" completed bash STUB')
        assert proc.returncode == 0, proc.stderr
        assert BODY[:100] not in proc.stdout, "the goal record reached the close's output"
        assert f"[t] status write: {GID} status=completed (goal record not shown:" in proc.stdout, proc.stdout
        assert "AFTER-THE-CALL" in proc.stdout

    def test_a_failed_write_keeps_its_code_and_stops_the_phase(self, tmp_path):
        proc = _harness(tmp_path, "echo partial-stdout; echo 'REFUSED (gate_x)' >&2; exit 1\n",
                        '_write_digest "[t] status write:" completed bash STUB')
        assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
        assert "AFTER-THE-CALL" not in proc.stdout, "set -e no longer stops the phase on a failed write"
        assert "partial-stdout" in proc.stdout, "a failed write's stdout was hidden"
        assert "REFUSED (gate_x)" in proc.stderr, "the refusal on stderr was lost"

    def test_a_failed_write_in_an_or_list_reaches_its_handler(self, tmp_path):
        proc = _harness(tmp_path, "exit 3\n",
                        '_write_digest "[t] tally:" "" bash STUB || echo "HANDLED rc=$?"')
        assert proc.returncode == 0, proc.stderr
        assert "HANDLED rc=3" in proc.stdout and "AFTER-THE-CALL" in proc.stdout, proc.stdout

    def test_stderr_of_a_landed_write_is_untouched(self, tmp_path):
        proc = _harness(tmp_path, "echo 'warning: field kept' >&2; cat RECORD\n",
                        '_write_digest "[t] tally:" "" bash STUB')
        assert proc.returncode == 0, proc.stderr
        assert "warning: field kept" in proc.stderr
        assert BODY[:100] not in proc.stdout and "AFTER-THE-CALL" in proc.stdout, proc.stdout


# --- (3) the wiring in do_verify --------------------------------------------------


def _joined_commands(body):
    """Each command of `body` on one line: backslash continuations joined."""
    out, buf = [], []
    for line in body.splitlines():
        buf.append(line.strip())
        if not line.rstrip().endswith("\\"):
            out.append(" ".join(x.rstrip("\\").strip() for x in buf))
            buf = []
    return out


def test_no_store_write_in_do_verify_prints_its_record_bare():
    """A bare call puts the whole goal record into the close's output again."""
    body = ITERATION_CLOSE.read_text(encoding="utf-8").split("\ndo_verify() {", 1)[1].split("\n}", 1)[0]
    starts = ('bash "$SCRIPT_DIR/aspirations-update-goal.sh"', 'bash "$SCRIPT_DIR/aspirations-complete-by.sh"',
              '"${update_cmd[@]}"', 'MIND_NOTE_SIGNED=1 "${update_cmd[@]}"')
    bare = [c for c in _joined_commands(body) if c.startswith(starts) and ">" not in c]
    assert bare == [], "store writes in do_verify that print the goal record: " + repr(bare)
    digested = [c for c in _joined_commands(body) if c.startswith("_write_digest ")]
    assert len(digested) == 4, digested  # complete-by, recurring tally, two status writes


# --- (4) closure-evidence-write.sh ------------------------------------------------


STUB_UPDATE_ECHO = """#!/usr/bin/env bash
echo "warning: precondition header ignored by this daemon" >&2
cat "$RECORD_FILE"
exit 0
"""

STUB_QUERY_EMPTY = """#!/usr/bin/env bash
printf '[{"id":"%s","goal_id":"%s","recurring":false,"achievedCount":0,"outcome_note":""}]\\n' "$QGID" "$QGID"
exit 0
"""


def test_a_landed_note_write_prints_its_warnings_without_the_record(tmp_path):
    core = tmp_path / "core" / "scripts"
    core.mkdir(parents=True)
    for name in ("closure-evidence-write.sh", "_python_launcher.sh", "record_echo_digest.py"):
        shutil.copy(SCRIPTS / name, core / name)
    (core / "aspirations-update-goal.sh").write_text(STUB_UPDATE_ECHO, encoding="utf-8")
    (core / "aspirations-query.sh").write_text(STUB_QUERY_EMPTY, encoding="utf-8")
    if (SCRIPTS / ".python-shim").is_dir():
        shutil.copytree(SCRIPTS / ".python-shim", core / ".python-shim")
    for f in core.iterdir():
        f.chmod(0o755)
    rec = tmp_path / "record.json"
    rec.write_text(_echo(_record()) + "\n", encoding="utf-8")
    note = tmp_path / "n.txt"
    note.write_text("worker closed this unit", encoding="utf-8")
    proc = subprocess.run(
        [BASH, (core / "closure-evidence-write.sh").as_posix(), "--goal", GID, "--source", "world",
         "--summary-file", str(note), "--prefix", "[worker-loop] close:"],
        capture_output=True, text=True, timeout=120,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "QGID": GID, "RECORD_FILE": str(rec)})
    assert proc.returncode == 0, proc.stderr
    assert f"outcome_note written to {GID}" in proc.stdout, proc.stdout
    assert "warning: precondition header ignored by this daemon" in proc.stdout, (
        "the write's warning, merged into its capture, was dropped: " + proc.stdout)
    assert BODY[:100] not in proc.stdout, "the goal record was re-emitted"
