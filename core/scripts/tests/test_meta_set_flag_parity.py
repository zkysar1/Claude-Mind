"""The real meta-set.sh and the in-process harness build the SAME daemon body ().

WHY THIS FILE EXISTS
_inprocess_meta.py drives the backpressure applier against the daemon handlers in this process.
It answers the applier's meta-set.sh calls by re-parsing the argv itself
(InProcessMeta._set_body). That is what lets the end-to-end rollback tests run without a
daemon, and it is also where they could agree with themselves: if the wrapper's real parser read
--remove --expect <json> differently from the harness, every rollback test would stay green
while the wrapper sent the daemon a body the daemon refuses.

So every case here runs a COPY of the real wrapper inside a throwaway project root whose
_runtime.sh is a stub: rt_call records the body it was handed and returns a canned ack, and
nothing else exists, so no case can reach a daemon. The body the WRAPPER built is compared, key
for key, with the body the HARNESS builds from the same argv. A flag added to one and not the
other fails here. (The pattern, and the reason a wrapper is copied rather than run in place, is
test_archive_wrapper_arg_guard.py.)

THE POSITIVE CONTROL: the plain three-positional call. Unless it logs exactly one POST with the
documented body, every 'nothing was sent' assertion below is vacuous, because the stub could not
have recorded a call.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent
_SCRIPTS = _TESTS.parent
for _p in (str(_SCRIPTS), str(_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _inprocess_meta import InProcessMeta  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

GEN = "aspiration-generation-strategy.yaml"
SEL = "goal-selection-strategy.yaml"

# Stand-in for core/scripts/_runtime.sh: exactly what meta-set.sh calls, and nothing else.
_STUB_RUNTIME = """#!/usr/bin/env bash
rt_call() {
    echo "$1 $2" >> "$METASET_STUB_LOG"
    printf '%s' "$4" > "$METASET_STUB_BODY"
    printf '%s' '{"status":"set","meta_change_id":"stub"}'
}
rt_python_launcher() { printf '%s' "$METASET_STUB_PYTHON"; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub rt_no_daemon_error: $1" >&2; exit 1; }
"""

# argv shapes the wrapper accepts. Each is sent to BOTH parsers.
VALID = {
    "plain": [SEL, "weights.novelty_bonus", "0.9"],
    "string-flag": ["encoding-strategy.yaml", "notes", "007", "--string"],
    "reason": [SEL, "weights.novelty_bonus", "0.9", "--reason", "tune the bonus"],
    "reason-first": ["--reason", "tune", SEL, "weights.novelty_bonus", "0.9"],
    "empty-reason": [SEL, "weights.novelty_bonus", "0.9", "--reason", ""],
    "remove-object": [GEN, "generation_heuristics[1]", "--remove", "--expect",
                      '{"id": "gh-002", "times_applied": 0}',
                      "--reason", "BACKPRESSURE ROLLBACK: x"],
    "remove-number": [SEL, "recent_penalties[2]", "--remove", "--expect", "0.3"],
    "remove-string": [SEL, "tags[1]", "--remove", "--expect", '"beta"'],
    "expect-before-remove": [SEL, "tags[1]", "--expect", '"beta"', "--remove"],
    "repair": [SEL, "weights.novelty_bonus", "0.6", "--repair", "--reason", "restore the value"],
    "repair-reason-first": ["--reason", "restore the value", "--repair", SEL,
                            "weights.novelty_bonus", "0.6"],
    "repair-without-reason": [SEL, "weights.novelty_bonus", "0.6", "--repair"],
}

# argv shapes the wrapper refuses with its usage line, before it builds anything.
REFUSED = {
    "no-arguments": [],
    "one-positional": [SEL],
    "two-positionals-no-remove": [SEL, "weights.novelty_bonus"],
    "remove-without-expect": [SEL, "tags[1]", "--remove"],
    "expect-without-remove": [SEL, "weights.novelty_bonus", "0.9", "--expect", "1"],
    "remove-with-a-value": [SEL, "tags[1]", "0.5", "--remove", "--expect", "0.5"],
    "remove-without-a-dotpath": [SEL, "--remove", "--expect", "1"],
}


@pytest.fixture
def sandbox(tmp_path):
    """A throwaway project root: a copy of the real wrapper plus the stub runtime."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(_SCRIPTS / "meta-set.sh", scripts / "meta-set.sh")
    # newline="\n": a CRLF stub would break a set -e bash script on a Windows checkout.
    with open(scripts / "_runtime.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_STUB_RUNTIME)
    return scripts, tmp_path / "rt_call.log", tmp_path / "rt_body.json"


def _run(sandbox, *argv):
    scripts, log, body = sandbox
    env = dict(os.environ)
    # Nothing here can reach a backend, but a test subprocess must never inherit own-cloud
    # (guard-955, rb-2983).
    env["STORAGE_BACKEND"] = "local"
    env["METASET_STUB_LOG"] = log.as_posix()
    env["METASET_STUB_BODY"] = body.as_posix()
    env["METASET_STUB_PYTHON"] = Path(sys.executable).as_posix()
    # The arguments reach the wrapper through a NUL-separated file. Handed over as argv, a native
    # Windows python's quoting is parsed again by MSYS bash, which mangles an argument that holds a
    # double quote and no space, such as '"beta"' (guard-5633, rb-100508).
    argfile = log.parent / "argv.nul"
    argfile.write_bytes(b"".join(a.encode("utf-8") + b"\0" for a in argv))
    r = subprocess.run(
        [BASH, "-c", 'mapfile -d "" -t a < "$1"; exec "$BASH" "$0" "${a[@]}"',
         (scripts / "meta-set.sh").as_posix(), argfile.as_posix()],
        capture_output=True, text=True, input="", env=env,
        cwd=str(scripts.parent.parent), timeout=60)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    sent = json.loads(body.read_text(encoding="utf-8")) if body.exists() else None
    return r, calls, sent


def test_positive_control_a_plain_set_posts_one_documented_body(sandbox):
    r, calls, sent = _run(sandbox, SEL, "weights.novelty_bonus", "0.9", "--reason", "tune")
    assert r.returncode == 0, r.stderr
    assert calls == ["POST /v1/meta/yaml/set"]
    assert sent == {"file": SEL, "dotpath": "weights.novelty_bonus", "value": "0.9",
                    "reason": "tune"}
    assert r.stdout.strip() == '{"status":"set","meta_change_id":"stub"}', r.stdout


@pytest.mark.parametrize("name", sorted(VALID))
def test_the_wrapper_and_the_harness_build_the_same_body(sandbox, name):
    argv = VALID[name]
    r, calls, sent = _run(sandbox, *argv)
    assert r.returncode == 0, f"{name}: rc={r.returncode} stderr={r.stderr!r}"
    assert calls == ["POST /v1/meta/yaml/set"], f"{name}: the stub logged {calls!r}"
    assert sent == InProcessMeta._set_body(list(argv)), (
        f"{name}: the wrapper sent {sent!r} but the harness would build "
        f"{InProcessMeta._set_body(list(argv))!r}")


def test_a_remove_sends_the_expected_element_typed_and_no_value(sandbox):
    r, calls, sent = _run(sandbox, GEN, "generation_heuristics[1]", "--remove", "--expect",
                          '{"id": "gh-002", "times_applied": 0}', "--reason", "why")
    assert r.returncode == 0, r.stderr
    assert sent == {"file": GEN, "dotpath": "generation_heuristics[1]", "remove": True,
                    "expect": {"id": "gh-002", "times_applied": 0}, "reason": "why"}
    assert "value" not in sent


@pytest.mark.parametrize("raw,typed", [("0.3", 0.3), ('"beta"', "beta"), ("7", 7)])
def test_the_expected_element_keeps_its_json_type(sandbox, raw, typed):
    r, _calls, sent = _run(sandbox, SEL, "xs[1]", "--remove", "--expect", raw)
    assert r.returncode == 0, r.stderr
    assert sent["expect"] == typed and type(sent["expect"]) is type(typed)


def test_a_plain_set_carries_no_remove_no_expect_and_no_repair(sandbox):
    _r, _calls, sent = _run(sandbox, SEL, "weights.novelty_bonus", "0.9")
    assert "remove" not in sent and "expect" not in sent and "repair" not in sent
    assert isinstance(sent["value"], str)


def test_a_repair_sends_the_declaration_with_its_reason(sandbox):
    r, calls, sent = _run(sandbox, SEL, "weights.novelty_bonus", "0.6", "--repair",
                          "--reason", "restore the value")
    assert r.returncode == 0, r.stderr
    assert calls == ["POST /v1/meta/yaml/set"]
    assert sent == {"file": SEL, "dotpath": "weights.novelty_bonus", "value": "0.6",
                    "repair": True, "reason": "restore the value"}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_a_malformed_call_is_refused_with_the_usage_line_and_sends_nothing(sandbox, name):
    r, calls, _sent = _run(sandbox, *REFUSED[name])
    assert r.returncode == 1, f"{name}: rc={r.returncode} stderr={r.stderr!r}"
    assert "Usage: meta-set.sh" in r.stderr, r.stderr
    assert calls == [], f"{name} reached the daemon: {calls!r}"
    assert r.stdout == ""


def test_an_expect_that_is_not_json_sends_nothing(sandbox):
    r, calls, _sent = _run(sandbox, SEL, "tags[1]", "--remove", "--expect", "{not json")
    assert r.returncode != 0
    assert calls == [], f"an unparseable --expect reached the daemon: {calls!r}"
    assert r.stdout == ""


def test_the_body_the_wrapper_builds_is_one_the_daemon_acts_on(sandbox, tmp_path):
    """The wrapper-to-daemon seam itself, with no harness parser in between."""
    h = InProcessMeta(tmp_path)
    kept = {"id": "gh-001", "times_applied": 0}
    appended = {"id": "gh-002", "times_applied": 0}
    h.seed(GEN, {"version": 1, "generation_heuristics": [dict(kept), dict(appended)]})
    r, _calls, sent = _run(sandbox, GEN, "generation_heuristics[1]", "--remove", "--expect",
                           json.dumps(appended), "--reason", "BACKPRESSURE ROLLBACK: parity")
    assert r.returncode == 0, r.stderr
    status, text = h._call(h.my.set_field, body=sent)
    assert status == 200, text
    assert json.loads(text)["status"] == "removed"
    assert h.load(GEN)["generation_heuristics"] == [kept]


def test_the_repair_body_the_wrapper_builds_reaches_the_daemon_as_a_declaration(sandbox, tmp_path):
    """The wrapper-to-daemon seam for --repair, with no harness parser in between."""
    h = InProcessMeta(tmp_path)
    h.seed(SEL, {"version": 1, "weights": {"novelty_bonus": 0.0}})
    h.seed_velocity(0.5)
    r, _calls, sent = _run(sandbox, SEL, "weights.novelty_bonus", "0.6", "--repair",
                           "--reason", "restore the value a rollback floored")
    assert r.returncode == 0, r.stderr
    status, text = h._call(h.my.set_field, body=sent)
    assert status == 200, text
    assert h.load(SEL)["weights"]["novelty_bonus"] == 0.6
    bp = h.meta / "backpressure.yaml"
    assert not bp.exists() or (h.backpressure().get("active_monitors") or []) == []
    assert h.meta_log()[-1]["repair"] is True
