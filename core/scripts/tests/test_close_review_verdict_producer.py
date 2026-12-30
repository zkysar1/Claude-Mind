"""Producer half of the close-review gate ().

The CONSUMER (`close-review-gate.py`) has been pinned since g-357-40/42; what had
no writer was the verdict artifact itself, so the gate could only ship dormant.
These cases pin the writer, and above all pin the two asymmetries that make it
worth having rather than merely present:

  * the machine may VETO an approval on its own evidence and may never GRANT one
    (guard-2564 — a label must not assert more than its predicate supports), and
  * a verdict is never invented: with neither --approve nor --reject nothing is
    written, so "the reviewer did not say" stays distinguishable from "the
    reviewer said no".

The coach g-012-02 fixture is reproduced here rather than imported from
test_close_review_coach_fixture.py on purpose: that file pins the CONSUMER's
behaviour against the shape, this one pins the PRODUCER's, and a shared import
would let one file's edit silently change the other's subject.

Every run pins CLOSE_REVIEW_LEDGER_DIR to tmp_path, so no case can write into the
real world ledger, and STORAGE_BACKEND=local (guard-955) so a tmp write can never
collide on a production object-store key.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PRODUCER = REPO_ROOT / "core" / "scripts" / "close-review-verdict.py"
GATE = REPO_ROOT / "core" / "scripts" / "close-review-gate.py"

sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
from goal_close_risk_tier import count_named_entities, named_entities  # noqa: E402

# The 16 entities the coach goal enumerated.
SOURCE_ENTITIES = [
    "g-012-02", "g-012-03", "g-012-04", "g-012-05",
    "guard-8801", "guard-8802", "guard-8803", "guard-8804",
    "rb-7701", "rb-7702", "rb-7703", "rb-7704",
    "asp-4401", "asp-4402", "sq-3301", "sig-2201",
]
# Same COUNT, last 6 identities displaced — the famous-name-prior substitution.
ARTIFACT_ENTITIES = SOURCE_ENTITIES[:10] + [
    "rb-7799", "rb-7798", "asp-4499", "asp-4498", "sq-3399", "sig-2299",
]

COACH_SOURCE = (
    "Catalogue each of the following and record its disposition: "
    + ", ".join(SOURCE_ENTITIES)
    + ". Deliverable is one row per entity."
)


def _fixture(tmp_path: Path, entities) -> Path:
    p = tmp_path / f"artifact-{len(entities)}-{abs(hash(tuple(entities))) % 9999}.txt"
    p.write_text("\n".join(f"- {e}: done" for e in entities), encoding="utf-8")
    return p


def _source(tmp_path: Path) -> Path:
    p = tmp_path / "source.txt"
    p.write_text(COACH_SOURCE, encoding="utf-8")
    return p


def _run(tmp_path: Path, *args, env_extra=None):
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"                  # guard-955
    env["CLOSE_REVIEW_LEDGER_DIR"] = str(tmp_path)    # never the real ledger
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(PRODUCER), *args],
                          capture_output=True, text=True, env=env, timeout=120)


def _run_gate(tmp_path: Path, goal: dict, closer: str):
    gj = tmp_path / "goal.json"
    gj.write_text(json.dumps(goal), encoding="utf-8")
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["CLOSE_REVIEW_LEDGER_DIR"] = str(tmp_path)
    env["CLOSE_REVIEW_GATE_ENABLED"] = "1"
    env["MIND_AGENT"] = closer
    return subprocess.run(
        [sys.executable, str(GATE), "--goal", goal["goal_id"], "--goal-json", str(gj)],
        capture_output=True, text=True, env=env, timeout=120)


def _coach_goal(goal_id="producer-coach-shape") -> dict:
    return {
        "goal_id": goal_id,
        "title": "Catalogue 16 entities and record dispositions",
        "description": COACH_SOURCE,
        "priority": "MEDIUM",
        "participants": ["agent"],
        "verification": {"outcomes": ["all 16 entries present in the artifact"]},
    }


# ─── the SSOT refactor: one regex, two views ──────────────────────────────────

def test_named_entities_and_count_share_one_definition():
    """count_named_entities must be exactly len(named_entities).

    The producer diffs entity SETS while the tier classifier counts them. A
    second regex in the producer would let the classifier route a goal to tier 2
    for entities the reviewer then could not see, with nothing failing when the
    two drifted.
    """
    assert count_named_entities(COACH_SOURCE) == 16
    assert len(named_entities(COACH_SOURCE)) == count_named_entities(COACH_SOURCE)
    assert named_entities(None) == set() and count_named_entities(None) == 0


def test_the_count_is_green_while_the_identities_are_wrong():
    """The founding incident, restated at the producer's own inputs."""
    src, art = named_entities(COACH_SOURCE), named_entities(" ".join(ARTIFACT_ENTITIES))
    assert len(src) == len(art) == 16          # the shipped criterion: GREEN
    assert len(src - art) == 6                 # what it never looked at
    assert len(art - src) == 6


# ─── outcome 2: the reviewer REJECTS the coach fixture citing check 2 ──────────

def test_coach_fixture_is_REJECTED_citing_source_fidelity(tmp_path):
    r = _run(tmp_path, "--goal", "coach", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--reject")
    assert r.returncode == 3, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["verdict"] == "REJECT"

    blob = " ".join(payload["findings"])
    assert "source-fidelity" in blob, payload["findings"]
    # The ids VERBATIM, not a count. The whole lesson of the founding incident is
    # that a number concealed the defect, so a finding reporting only "6" would
    # repeat the mistake it exists to report.
    for missing in ("asp-4401", "asp-4402", "rb-7703", "rb-7704", "sq-3301", "sig-2201"):
        assert missing in blob, f"{missing} not named in findings: {payload['findings']}"
    assert payload["fidelity"]["counts_match"] is True, (
        "the record must preserve that the count-based criterion was GREEN — that "
        "is what shows a future reader why counting was not enough")
    assert payload["fidelity"]["substitution_signature"] is True


def test_the_record_reproduces_its_own_verdict(tmp_path):
    """guard-3743: a decision record carries the inputs its verdict follows from.

    A reader with only the artifact must be able to recompute REJECT without the
    session that wrote it.
    """
    r = _run(tmp_path, "--goal", "coach", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--reject")
    fid = json.loads(r.stdout)["fidelity"]
    recomputed = "APPROVE" if not fid["missing"] else "REJECT"
    assert recomputed == json.loads(r.stdout)["verdict"]
    assert set(fid["source_entities"]) - set(fid["artifact_entities"]) == set(fid["missing"])


# ─── the asymmetry: veto yes, grant no (guard-2564) ───────────────────────────

def test_approve_is_REFUSED_when_the_fidelity_diff_fails(tmp_path):
    """The load-bearing case. A reviewer asserting the judgment checks passed
    cannot override the mechanical one, so the APPROVE label can never outrun the
    evidence. Without this the producer would happily write the very verdict the
    founding incident produced."""
    r = _run(tmp_path, "--goal", "coach", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--approve", "--write")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSING to write APPROVE" in r.stderr
    # and nothing was written
    assert not (tmp_path / "audit-reports" / "close-reviews" / "coach.json").exists()


def test_a_faithful_artifact_CAN_be_approved(tmp_path):
    """The positive control for the case above: the refusal must be caused by the
    failing diff, not by --approve being unreachable in general."""
    r = _run(tmp_path, "--goal", "ok", "--reviewer", "peer", "--closer", "alpha",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
             "--approve")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["verdict"] == "APPROVE"
    assert payload["fidelity"]["passed"] is True
    assert payload["findings"] == []


def test_self_review_is_REFUSED_at_production_time(tmp_path):
    r = _run(tmp_path, "--goal", "ok", "--reviewer", "alpha", "--closer", "alpha",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
             "--approve", "--write")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "self-review" in r.stderr
    assert not (tmp_path / "audit-reports" / "close-reviews" / "ok.json").exists()


def test_no_verdict_is_invented(tmp_path):
    """Neither flag => nothing written, and a distinct rc. A default verdict in
    either direction would make silence indistinguishable from a decision."""
    r = _run(tmp_path, "--goal", "ok", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)))
    assert r.returncode == 2, r.stdout + r.stderr
    assert json.loads(r.stdout)["verdict"] is None
    assert not (tmp_path / "audit-reports" / "close-reviews" / "ok.json").exists()


# ─── outcome 1, end to end: the artifact the GATE actually accepts ────────────

def test_producer_APPROVE_satisfies_the_gate_and_REJECT_does_not(tmp_path):
    """The contract that matters: schema-valid means the consumer accepts it.

    Both halves in one case on purpose — an APPROVE that releases proves the
    producer speaks the gate's schema, and a REJECT that does NOT release proves
    the release came from the verdict rather than from the artifact merely
    existing at the path.
    """
    goal = _coach_goal()
    src, good = _source(tmp_path), _fixture(tmp_path, SOURCE_ENTITIES)
    bad = _fixture(tmp_path, ARTIFACT_ENTITIES)

    assert _run_gate(tmp_path, goal, "alpha").returncode == 1, "no verdict must refuse"

    r = _run(tmp_path, "--goal", goal["goal_id"], "--reviewer", "peer-bravo",
             "--closer", "alpha", "--source-file", str(src),
             "--artifact-file", str(bad), "--reject", "--write")
    assert r.returncode == 3, r.stdout + r.stderr
    assert _run_gate(tmp_path, goal, "alpha").returncode == 1, (
        "a REJECT on file must not release the close")

    r = _run(tmp_path, "--goal", goal["goal_id"], "--reviewer", "peer-bravo",
             "--closer", "alpha", "--source-file", str(src),
             "--artifact-file", str(good), "--approve", "--write")
    assert r.returncode == 0, r.stdout + r.stderr
    g = _run_gate(tmp_path, goal, "alpha")
    assert g.returncode == 0, g.stdout + g.stderr
    assert "peer-bravo" in g.stdout


def test_a_produced_APPROVE_by_the_CLOSER_still_cannot_release(tmp_path):
    """Independence end to end. --closer is optional on the producer, so a caller
    can omit it and write a self-approval; the GATE must still refuse. This pins
    that the producer's refusal is a convenience, never the only defence."""
    goal = _coach_goal("producer-selfapprove")
    r = _run(tmp_path, "--goal", goal["goal_id"], "--reviewer", "alpha",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
             "--approve", "--write")   # no --closer: producer cannot know
    assert r.returncode == 0, r.stdout + r.stderr
    assert _run_gate(tmp_path, goal, "alpha").returncode == 1, (
        "the gate must refuse a verdict whose reviewer is the closing agent even "
        "when the producer was not told who the closer is")


# ─── outcome 3, the routing half: a REJECT reaches the GOAL, not just the ledger ──

def _verdict_file(tmp_path: Path, goal_id: str) -> Path:
    """Where CLOSE_REVIEW_LEDGER_DIR=tmp_path actually puts the artifact.

    Spelled out rather than guessed. The gate nests it under
    audit-reports/close-reviews/ (guard-599 — place under an EXISTING
    top-level dir), so a bare tmp_path/<goal>.json misses it — and the
    `assert not ...exists()` cases would then pass VACUOUSLY, which is the
    reason this is a helper instead of a literal repeated six times.
    """
    return tmp_path / "audit-reports" / "close-reviews" / f"{goal_id}.json"


def _latest_verdict(tmp_path: Path, goal_id: str) -> dict:
    """The goal's CURRENT verdict, read the way the gate reads it.

    The ledger is an append-only TRAIL (a JSON list) since g-357-41 / F11 — a
    re-review must not erase its predecessor — so a test asserting on "the
    verdict" wants the LAST entry, not the whole file. Mirrors
    close_review_gate.read_verdict, including its tolerance for the pre-F11
    single-object shape that still exists on disk.
    """
    data = json.loads(_verdict_file(tmp_path, goal_id).read_text(encoding="utf-8"))
    if isinstance(data, list):
        assert data, "verdict trail is empty"
        return data[-1]
    return data


def _producer_module():
    """close-review-verdict.py by path — its filename is hyphenated."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("close_review_verdict", PRODUCER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_route_command_calls_the_shared_writer_with_the_findings():
    """The argv, not a second append implementation.

    `goal-field-append.sh` owns the CAS read-modify-write for goal text fields;
    a hand-rolled append here would be a copy that drifts silently when that
    writer changes. So what is pinned is the CALL, with the note on stdin and
    never in argv (g-115-13071).
    """
    m = _producer_module()
    findings = ["source-fidelity: asp-4401 absent"]
    cmd = m.route_command("g-1-1", "world", findings)
    from _runtime_bash import BASH
    assert cmd[0] == BASH and Path(cmd[0]).is_absolute(), (
        "bash must be the canonical absolute binary, never a bare argv[0] nor "
        "the System32 WSL stub (guard-580)")
    assert cmd[1].endswith("goal-field-append.sh")
    assert cmd[2:5] == ["--source", "world", "g-1-1"]
    assert cmd[5] == "progress_note"
    assert cmd[6].startswith("close-review-reject:")
    assert cmd[7:] == ["--value-stdin"]
    text = m.route_text("peer-bravo", findings)
    assert "asp-4401" in text and "peer-bravo" in text
    assert "blocked until" in text, "the note must say the close is blocked"


def test_routed_note_never_opens_with_a_JSON_opener():
    """guard-6075 Cause A. On an EMPTY progress_note the composed value's first
    byte is this note's own, and goal-field-append refuses '{' or '[' with rc=5.
    A bracketed header failed routing on every goal that had no progress_note
    (measured on g-115-10935, 2026-09-26: pre_len 0, rc=5, verdict unrouted)."""
    m = _producer_module()
    for verdict in ("REJECT", "APPROVE_WITH_NOTES"):
        text = m.route_text("peer-bravo", ["x"], verdict)
        assert text[:1] not in ("{", "["), (verdict, text[:40])


def test_a_long_note_with_backslash_pairs_reaches_the_writer_whole(tmp_path, monkeypatch):
    """ F11. The note used to ride as the last argv element. On
    Windows an argument holding whitespace is cut to 8,186 characters on its way
    into bash, and a backslash pair in it collapses to one, both with rc 0.
    Measured 2026-11-01: a 13,298-character REJECT reached its goal as its first
    8,186 characters while 'findings routed' printed.

    The writer is a stand-in that records the note it received, run through the
    real bash, so the hop is the one production crosses. It reads the note
    wherever it arrives, so a note moved back into argv is compared too."""
    m = _producer_module()
    out = tmp_path / "received.txt"
    (tmp_path / "goal-field-append.sh").write_text(
        "# Stand-in for the writer: record the note this call carried, nothing else.\n"
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = --value-stdin ]; then cat > "$OUT"; exit 0; fi\n'
        '  last="$1"; shift\n'
        "done\n"
        'printf %s "$last" > "$OUT"\n', encoding="utf-8", newline="\n")
    monkeypatch.setattr(m, "SCRIPT_DIR", tmp_path)
    monkeypatch.setenv("OUT", out.as_posix())
    findings = [rf"F{i}: \\srv\share\notes — not C:\Users\peer " + "x" * 120
                for i in range(80)]
    text = m.route_text("peer", findings)
    assert len(text) > 8186 and "\\\\" in text, "the note must carry both conditions"
    assert m.route_findings("g-9-9", "world", "peer", findings) is True
    assert out.read_text(encoding="utf-8") == text


def test_the_writer_path_reaches_bash_in_posix_form(monkeypatch):
    """ T7. bash strips the backslashes of a str(WindowsPath)
    (guard-581), so the writer's path must reach it with forward slashes. A
    SCRIPT_DIR shaped like a Windows checkout makes a backslash path fail here on
    every platform; on Linux the tests above only ever see a POSIX path."""
    from pathlib import PureWindowsPath
    m = _producer_module()
    monkeypatch.setattr(m, "SCRIPT_DIR",
                        PureWindowsPath(r"C:\Users\peer\mind-repo\core\scripts"))
    cmd = m.route_command("g-1-1", "world", ["x"])
    assert cmd[1] == "C:/Users/peer/mind-repo/core/scripts/goal-field-append.sh"


def test_routing_does_not_depend_on_where_temp_files_live(tmp_path, monkeypatch):
    """ review F-A and F-B. The note used to go through a temp file:
    Windows refused its unlink while another process held it open, and bash_cmd
    refused its path when TEMP sat under a name with an apostrophe. It now goes
    on stdin, as UTF-8 bytes, so no temp file is made and no TEMP path is in argv."""
    import tempfile
    m = _producer_module()
    odd = tmp_path / "o'brien"
    odd.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(odd))
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw.get("input")
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")
    monkeypatch.setattr(m.subprocess, "run", run)
    assert m.route_findings("g-9-9", "world", "peer", ["x"]) is True
    assert seen["cmd"][7:] == ["--value-stdin"]
    assert seen["input"] == m.route_text("peer", ["x"]).encode("utf-8")
    assert list(odd.iterdir()) == []


def test_the_marker_lets_a_RE_review_through_but_not_a_repeat():
    """Idempotency keyed on the FINDINGS, which is the load-bearing choice.

    A goal-keyed marker would make the first review's note permanent and swallow
    every later one — so rework that fixes defect A and exposes defect B would
    leave B unrecorded, which is precisely the case this routing serves.
    """
    m = _producer_module()
    first = ["source-fidelity: asp-4401 absent"]
    assert m.route_marker(first) == m.route_marker(list(first))     # repeat: same
    assert m.route_marker(first) != m.route_marker(["traceability: outcome 2 unmet"])


def test_routing_fires_on_a_written_REJECT_and_on_nothing_else(tmp_path, monkeypatch):
    """Three conditions in one case because it is their CONJUNCTION that matters:
    an APPROVE has nothing to rework, and a dry run must leave no trace anywhere.
    """
    m = _producer_module()
    calls = []
    monkeypatch.setattr(m, "route_findings", lambda *a, **k: calls.append(a) or True)
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    src, good, bad = _source(tmp_path), _fixture(tmp_path, SOURCE_ENTITIES), \
        _fixture(tmp_path, ARTIFACT_ENTITIES)
    base = ["--goal", "g-9-9", "--reviewer", "peer", "--source-file", str(src)]

    assert m.main(base + ["--artifact-file", str(bad), "--reject"]) == 3
    assert calls == [], "a DRY RUN must route nothing"

    assert m.main(base + ["--artifact-file", str(good), "--approve", "--write",
                          "--route-to-goal", "world"]) == 0
    assert calls == [], "an APPROVE has nothing to rework"

    assert m.main(base + ["--artifact-file", str(bad), "--reject", "--write",
                          "--route-to-goal", "world"]) == 3
    assert len(calls) == 1, "a WRITTEN REJECT must route"
    goal_id, source, reviewer, findings = calls[0]
    assert (goal_id, source, reviewer) == ("g-9-9", "world", "peer")
    assert any("asp-4401" in f for f in findings)


def test_a_ledger_path_a_strict_stdout_cannot_encode_still_routes(tmp_path, monkeypatch):
    """ review F-E. main prints "<verdict> written -> <path>" before it
    routes. On a strict stdout that cannot encode a character of the ledger path
    that print raised, so the verdict was on disk and routing was never tried."""
    import io
    m = _producer_module()
    calls = []
    monkeypatch.setattr(m, "route_findings", lambda *a, **k: calls.append(a) or True)
    ledger = tmp_path / "ledger_ж"
    ledger.mkdir()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(ledger))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", errors="strict"))
    rc = m.main(["--goal", "g-9-9", "--reviewer", "peer", "--source-file", str(_source(tmp_path)),
                 "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)), "--reject",
                 "--write", "--route-to-goal", "world"])
    sys.stdout.flush()
    assert rc == 3
    assert len(calls) == 1, "routing must still run after the verdict line"
    assert b"written -> " in raw.getvalue() and b"\\u0436" in raw.getvalue()


def test_a_routing_failure_is_LOUD_and_never_crashes_the_verdict(monkeypatch, capsys):
    """Both failure branches, with the writer STUBBED — never invoked for real.

    An unrouted REJECT looks exactly like a goal nobody found defects in, so the
    failure must be audible; and the verdict artifact is already on disk by this
    point, so it must not raise.

    The stub is not fastidiousness: `goal-field-append.sh` writes the live goal
    store, and a test that calls it for its non-zero exit is one existing goal id
    away from appending a fabricated review note to real work.
    """
    m = _producer_module()
    finding = ["source-fidelity: asp-4401 absent"]

    def boom(*a, **k):
        raise OSError("no such file")
    monkeypatch.setattr(m.subprocess, "run", boom)
    assert m.route_findings("g-9-9", "world", "peer", finding) is False
    err = capsys.readouterr().err
    assert "ROUTING FAILED" in err and "OSError" in err and "NOT annotated" in err

    monkeypatch.setattr(m.subprocess, "run",
                        lambda *a, **k: m.subprocess.CompletedProcess(
                            a[0], 2, b"", b"goal g-9-9 not found"))
    assert m.route_findings("g-9-9", "world", "peer", finding) is False
    err = capsys.readouterr().err
    assert "ROUTING FAILED (rc=2)" in err and "goal g-9-9 not found" in err

    # PIN FLIPPED 2026-09-03 ( independent re-review, finding F4).
    # This asserted SILENCE on the empty case, on the reading that "nothing to
    # route is a no-op, not a failure report". The function's own docstring
    # says the opposite two lines up — "It must also never be silent: an
    # unrouted REJECT looks exactly like a goal nobody found defects in" — and
    # the docstring is right, because the ONLY call site is behind
    # `if args.route_to_goal and payload["verdict"] != "APPROVE"`: reaching
    # here means a caller explicitly asked to route rework from a
    # close-blocking verdict and there was none. That is the stall the module
    # docstring warns about ("blocks the close without routing the rework"),
    # not a benign no-op.
    #
    # The RETURN contract is unchanged (still False, still no raise) — only the
    # silence is gone. Flipping a pin is worth this much comment because the
    # move is indistinguishable from covering up a regression when it isn't
    # explained.
    monkeypatch.setattr(m.subprocess, "run", boom)
    assert m.route_findings("g-9-9", "world", "peer", []) is False
    err = capsys.readouterr().err
    assert "NOTHING ROUTED" in err and "no findings" in err


# --------------------- : a failed routing is retried safely ---------------------

LOCK_STDERR = ("write failed (rc=1) and an independent store read does not show it "
               "landed: Could not acquire lock: ayoai-mind/world/aspirations.lock. Re-run "
               "the identical command — the marker keeps the retry idempotent.")


def _fake_append(notes: dict, calls: list, fail_first: int):
    """Stand-in for goal-field-append.sh with its marker idempotency: an append whose
    marker already stands changes nothing. The first `fail_first` calls fail the way
    a lock timeout does. Anything that is not that writer fails the test loudly."""
    def run(cmd, **kw):
        assert str(cmd[1]).endswith("goal-field-append.sh"), cmd[:2]
        calls.append(cmd)
        if len(calls) <= fail_first:
            return subprocess.CompletedProcess(cmd, 6, b"", LOCK_STDERR.encode("utf-8"))
        goal, marker = cmd[4], cmd[6]
        assert cmd[7:] == ["--value-stdin"], cmd[7:]
        text = kw["input"].decode("utf-8")
        if marker not in notes.get(goal, ""):
            notes[goal] = notes.get(goal, "") + f"\n[{marker}]\n{text}"
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")
    return run


def _entries(tmp_path: Path, goal_id: str) -> list:
    return json.loads(_verdict_file(tmp_path, goal_id).read_text(encoding="utf-8"))


@pytest.fixture
def isolated_producer(tmp_path, monkeypatch):
    """The producer against a tmp ledger, with no goal-store read and no real sleep."""
    import types
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(m._gate(), "load_goal", lambda gid, source: {})
    slept = []
    monkeypatch.setattr(m, "time", types.SimpleNamespace(sleep=slept.append))
    return m, slept


def test_a_lock_failure_is_retried_and_lands_the_note_once(tmp_path, monkeypatch, capsys,
                                                           isolated_producer):
    """Measured in the  cycle: a lock timeout on the shared goal store failed 2
    of 3 routings. The retry must land the note exactly once and add no verdict entry."""
    m, slept = isolated_producer
    notes, calls = {}, []
    monkeypatch.setattr(m.subprocess, "run", _fake_append(notes, calls, fail_first=1))
    argv = ["--goal", "g-9-9", "--reviewer", "peer", "--source-file", str(_source(tmp_path)),
            "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)), "--reject",
            "--write", "--route-to-goal", "world"]
    assert m.main(argv) == 3
    out, err = capsys.readouterr()
    assert len(calls) == 2 and slept == [m.ROUTE_BACKOFF_S[0]]
    assert "routing attempt 1 failed (rc=6)" in err and "ROUTING FAILED" not in err
    marker = calls[0][6]
    assert f"({marker})" in out and notes["g-9-9"].count(marker) == 1
    assert len(_entries(tmp_path, "g-9-9")) == 1

    # POSITIVE CONTROL (guard-2903): the old advice, re-running the verdict command,
    # adds a second entry while the marker keeps the note single. So the one-entry
    # check above can see a duplicate, and the note count alone could not.
    assert m.main(argv) == 3
    assert len(_entries(tmp_path, "g-9-9")) == 2 and notes["g-9-9"].count(marker) == 1


def test_a_routing_that_keeps_failing_names_route_only_and_route_only_lands_it(
        tmp_path, monkeypatch, capsys, isolated_producer):
    """The retry the failure names must route the RECORDED verdict and write no entry,
    and the message must not repeat the writer's "Re-run the identical command"."""
    m, slept = isolated_producer
    notes, calls = {}, []
    monkeypatch.setattr(m.subprocess, "run", _fake_append(notes, calls, fail_first=99))
    assert m.main(["--goal", "g-9-9", "--reviewer", "peer",
                   "--source-file", str(_source(tmp_path)),
                   "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
                   "--reject", "--write", "--route-to-goal", "world"]) == 3
    err = capsys.readouterr().err
    tries = 1 + len(m.ROUTE_BACKOFF_S)
    assert len(calls) == tries and slept == list(m.ROUTE_BACKOFF_S)
    assert f"ROUTING FAILED (rc=6) after {tries} attempts" in err
    assert "Could not acquire lock" in err and "--route-only" in err
    assert "Re-run the identical command" not in err
    failed_marker = calls[0][6]

    monkeypatch.setattr(m.subprocess, "run", _fake_append(notes, calls, fail_first=0))
    route = ["--goal", "g-9-9", "--route-to-goal", "world", "--route-only"]
    assert m.main(["--reviewer", "peer"] + route) == 0
    assert calls[-1][6] == failed_marker, "route-only must route the same findings"
    assert notes["g-9-9"].count(failed_marker) == 1
    assert len(_entries(tmp_path, "g-9-9")) == 1, "route-only wrote a verdict entry"

    # Refusals, none of which may call the writer.
    before = len(calls)
    assert m.main(["--reviewer", "someone-else"] + route) == 1
    assert "superseded" in capsys.readouterr().err
    assert m.main(["--goal", "g-9-1", "--reviewer", "peer", "--route-to-goal", "world",
                   "--route-only"]) == 1
    assert "no verdict is recorded" in capsys.readouterr().err
    assert m.main(["--goal", "g-9-7", "--reviewer", "peer",
                   "--source-file", str(_source(tmp_path)),
                   "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
                   "--approve", "--write"]) == 0
    assert m.main(["--goal", "g-9-7", "--reviewer", "peer", "--route-to-goal", "world",
                   "--route-only"]) == 1
    assert "plain APPROVE" in capsys.readouterr().err
    with pytest.raises(SystemExit) as usage:
        m.main(["--reviewer", "peer", "--write"] + route)
    assert usage.value.code == 2
    assert len(calls) == before


def test_only_the_writers_rerun_sentence_is_cut_from_the_failure(monkeypatch, capsys):
    """A verify failure (rc 7, not retried) carries a warning after the re-run advice.
    Cutting from the advice to the end dropped that warning with it."""
    m = _producer_module()
    text = ("write verification FAILED (confirmed): marker absent. Re-run the identical "
            "command — the marker keeps the retry idempotent. To inspect this one "
            "field's history use history.py list; DO NOT run history.py restore.")
    monkeypatch.setattr(m.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(
                            cmd, 7, b"", text.encode("utf-8")))
    assert m.route_findings("g-9-9", "world", "peer", ["x"]) is False
    err = capsys.readouterr().err
    assert "ROUTING FAILED (rc=7) —" in err and "Re-run the identical" not in err
    assert "marker absent." in err and "DO NOT run history.py restore" in err


# ---------------------  re-review: F2, F3, F5 ---------------------

def test_reviewed_at_is_stamped_on_every_written_verdict(tmp_path):
    """F2. WHEN a review happened was unrecoverable from the artifact — absent
    from the producer, the gate and the skill alike. Nothing gates on it; it is
    the audit field that makes a ledger row datable at all."""
    r = _run(tmp_path, "--goal", "g-9-9", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
             "--approve", "--write")
    assert r.returncode == 0, r.stdout + r.stderr
    rec = _latest_verdict(tmp_path, "g-9-9")
    # naive ISO-8601 to the second, the repo-wide stamp shape
    assert len(rec["reviewed_at"]) == 19 and rec["reviewed_at"][10] == "T"


def test_a_written_verdict_names_its_closer_from_the_goal_record(tmp_path, monkeypatch,
                                                                 capsys):
    """. Stats attributed a verdict to its closer's role by joining the goal
    record, and a goal leaves the live store when its aspiration is archived or it is
    evicted, so the verdict fell out of its role's rate. The verdict now copies the
    closer at write time; a goal with no live record leaves the fields absent, loudly."""
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    record = {"id": "g-9-9", "title": "not copied", "completed_by": "alpha",
              "completed_by_role": "worker", "completed_by_sid": "5af0e472-0000"}
    monkeypatch.setattr(m._gate(), "load_goal",
                        lambda gid, source: record if gid == "g-9-9" else {})
    base = ["--reviewer", "peer", "--source-file", str(_source(tmp_path)),
            "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)), "--approve", "--write"]
    assert m.main(["--goal", "g-9-9"] + base) == 0
    rec = _latest_verdict(tmp_path, "g-9-9")
    assert {k: rec.get(k) for k in m.CLOSER_FIELDS} == {
        "completed_by": "alpha", "completed_by_role": "worker",
        "completed_by_sid": "5af0e472-0000"}
    assert "title" not in rec
    assert m.main(["--goal", "g-9-8"] + base) == 0
    assert not any(k in _latest_verdict(tmp_path, "g-9-8") for k in m.CLOSER_FIELDS)
    assert "does not name its closer" in capsys.readouterr().err


def test_an_open_goal_is_reported_open_and_only_a_missing_record_reads_missing(
        tmp_path, monkeypatch, capsys):
    """. closer_of() answered {} both for a goal with no live record and for a
    live goal whose record names no closer, so every review of an open review request
    (g-375-116 offers them) printed "no live goal record" over a record that exists. The
    open goal, the closed record without a closer and the missing record now print
    apart, and none of the three verdicts carries a closer field."""
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    records = {"g-9-5": {"id": "g-9-5", "status": "pending", "claimed_by": "alpha"},
               "g-9-6": {"id": "g-9-6", "status": "completed"}}
    monkeypatch.setattr(m._gate(), "load_goal", lambda gid, source: records.get(gid, {}))
    base = ["--reviewer", "peer", "--source-file", str(_source(tmp_path)),
            "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)), "--approve", "--write"]
    assert m.main(["--goal", "g-9-5"] + base) == 0
    err = capsys.readouterr().err
    assert "g-9-5 is still open (pending)" in err and "no live goal record" not in err
    assert m.main(["--goal", "g-9-6"] + base) == 0
    err = capsys.readouterr().err
    assert "the record of g-9-6 (completed) names no closer" in err
    assert "no live goal record" not in err and "still open" not in err
    # POSITIVE CONTROL (guard-2903): the two absence checks above can fail, since the
    # missing record still prints the very line they look for.
    assert m.main(["--goal", "g-9-4"] + base) == 0
    err = capsys.readouterr().err
    assert "no live goal record for g-9-4" in err and "still open" not in err
    for gid in ("g-9-5", "g-9-6", "g-9-4"):
        assert not any(k in _latest_verdict(tmp_path, gid) for k in m.CLOSER_FIELDS)


def test_approve_with_notes_releases_the_close_AND_routes_its_notes(tmp_path, monkeypatch):
    """F3. The binary forced a reviewer with non-blocking observations to either
    REJECT a sound close or drop the observations.

    Both halves are asserted together because either alone is a different (and
    broken) feature: a third state the GATE does not recognise silently behaves
    as REJECT, and one that does not ROUTE leaves the notes in a ledger nobody
    reads — which is the same "reaches the ledger and nobody else" defect the
    REJECT routing already exists to fix.
    """
    m = _producer_module()
    calls = []
    monkeypatch.setattr(m, "route_findings", lambda *a, **k: calls.append((a, k)) or True)
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    rc = m.main(["--goal", "g-9-9", "--reviewer", "peer",
                 "--source-file", str(_source(tmp_path)),
                 "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
                 "--approve-with-notes", "--finding", "naming is inconsistent",
                 "--write", "--route-to-goal", "world"])
    assert rc == 0, "an approval is an approval — it must not exit like a REJECT"
    rec = _latest_verdict(tmp_path, "g-9-9")
    assert rec["verdict"] == "APPROVE_WITH_NOTES"
    assert len(calls) == 1, "notes that reach only the ledger reach nobody"
    assert calls[0][1]["verdict"] == "APPROVE_WITH_NOTES"


def test_the_gate_RELEASES_on_approve_with_notes(tmp_path):
    """The consumer half of F3, pinned separately. A third state the producer can
    write but the gate does not recognise would read as 'not APPROVE' and behave
    as a REJECT while looking like a third state — the exact trap the producer's
    own VERDICTS comment predicted."""
    # via the producer's own loader, so this pins the SAME module object the
    # producer consults — not a second copy that could diverge from it.
    g = _producer_module()._gate()
    assert g.releases_close("APPROVE_WITH_NOTES")
    assert g.releases_close("  approve_with_notes  "), "written by one hand, read by another"
    assert g.releases_close("APPROVE")
    assert not g.releases_close("REJECT")
    assert not g.releases_close(None)


def test_approve_with_notes_carrying_no_notes_is_REFUSED(tmp_path):
    """Same rule as the fidelity veto (guard-2564): the label may not assert more
    than the record carries. 'With notes' and no notes is a lie in the direction
    that matters, because it releases a close."""
    r = _run(tmp_path, "--goal", "g-9-9", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
             "--approve-with-notes", "--write")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "no notes" in r.stderr
    assert not _verdict_file(tmp_path, "g-9-9").exists()


def test_approve_with_notes_is_still_subject_to_the_fidelity_VETO(tmp_path):
    """It is an APPROVAL, so the machine veto applies unchanged. Adding a third
    state must not open a lane around the one check that is mechanised."""
    r = _run(tmp_path, "--goal", "g-9-9", "--reviewer", "peer",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--approve-with-notes", "--finding", "x", "--write")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSING to write APPROVE_WITH_NOTES" in r.stderr
    assert not _verdict_file(tmp_path, "g-9-9").exists()


def test_a_reviewer_may_REJECT_their_own_close(tmp_path):
    """F5. The independence guard used to fire on any --closer match regardless
    of verdict, so recording a REJECT on your own work was refused.

    Finding fault in your own close is the one direction that needs no
    independence — refusing it suppressed the RECORD, not the conflict. The gate
    itself has always scoped the same function to approvals only
    (`independence_defect(v, agent) if approved else None`), and the function's
    docstring opens 'Why this APPROVE verdict is not an INDEPENDENT review'.
    """
    r = _run(tmp_path, "--goal", "g-9-9", "--reviewer", "same", "--closer", "same",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--reject", "--write")
    assert r.returncode == 3, r.stdout + r.stderr
    rec = _latest_verdict(tmp_path, "g-9-9")
    assert rec["verdict"] == "REJECT"


def test_self_APPROVAL_is_still_refused_in_both_approving_forms(tmp_path):
    """The other half of F5, and the reason the scoping is by RELEASING verdict
    rather than by the --approve flag: APPROVE_WITH_NOTES releases a close too,
    so it must not become a self-review bypass."""
    for extra in (["--approve"], ["--approve-with-notes", "--finding", "x"]):
        r = _run(tmp_path, "--goal", "g-9-9", "--reviewer", "same", "--closer", "SAME",
                 "--source-file", str(_source(tmp_path)),
                 "--artifact-file", str(_fixture(tmp_path, SOURCE_ENTITIES)),
                 *extra, "--write")
        assert r.returncode == 1, (extra, r.stdout + r.stderr)
        assert "self-review" in r.stderr
        assert not _verdict_file(tmp_path, "g-9-9").exists()


# ─── F11: the ledger is an append-only audit trail () ───────────────
#
# The producer used to be a raw Path.write_text over a ONE-OBJECT-PER-GOAL key
# (the call guard-996 names): no version check, no merge, no warning. A second
# reviewer therefore ERASED the first. That is not an ordinary lost update --
# REJECT -> rework -> re-review is the NORMAL path this gate is built around, so
# the trail destroyed its own history by construction, and the override RATE
# read off this store (rb-4452, the documented precondition for enabling the
# gate) under-counted exactly the goals that needed the most review.
#
# Measured 2026-09-03: a 9-finding REJECT survived only because its author had
# hand-archived it first. These tests exist so that stops being luck.

def test_F11_a_second_verdict_APPENDS_and_does_not_erase_the_first(tmp_path):
    r1 = _run(tmp_path, "--goal", "g-f11-1", "--reviewer", "alice", "--closer", "carol",
              "--source-file", str(_source(tmp_path)),
              "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
              "--reject", "--write")
    assert r1.returncode == 3, r1.stdout + r1.stderr

    r2 = _run(tmp_path, "--goal", "g-f11-1", "--reviewer", "bob", "--closer", "carol",
              "--source-file", str(_source(tmp_path)),
              "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
              "--reject", "--write")
    assert r2.returncode == 3, r2.stdout + r2.stderr

    trail = json.loads(_verdict_file(tmp_path, "g-f11-1").read_text(encoding="utf-8"))
    assert isinstance(trail, list), "ledger must be an append-only list, not a single object"
    assert len(trail) == 2, f"second verdict erased the first: {trail}"
    assert [v["reviewer"] for v in trail] == ["alice", "bob"], trail


def test_F11_a_pre_existing_single_object_ledger_migrates_without_loss(tmp_path):
    """The pre-F11 shape is still on disk in production, so this leg is live.

    Migration must PRESERVE the old verdict as entry 0 -- destroying it while
    fixing the destroy-the-prior-verdict bug would be the same defect wearing
    the fix's clothes.
    """
    legacy = _verdict_file(tmp_path, "g-f11-2")
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps(
        {"verdict": "REJECT", "reviewer": "prior-reviewer", "findings": ["kept"]}),
        encoding="utf-8")

    r = _run(tmp_path, "--goal", "g-f11-2", "--reviewer", "newcomer", "--closer", "carol",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--reject", "--write")
    assert r.returncode == 3, r.stdout + r.stderr

    trail = json.loads(legacy.read_text(encoding="utf-8"))
    assert isinstance(trail, list) and len(trail) == 2, trail
    assert trail[0]["reviewer"] == "prior-reviewer", "legacy verdict destroyed by migration"
    assert trail[0]["findings"] == ["kept"]
    assert trail[1]["reviewer"] == "newcomer"


# ─── : citation attestation, and short-sha identity ──────────────────
#
# A source that CITES an id it leans on is not asking the artifact to carry it,
# so a verbatim miss there is not the founding defect. The reviewer may attest
# that, per id with a role reason; the machine refuses the attestation under the
# substitution signature, where the "missing" ids are replaced identities.

CITING_SOURCE = ("Close g-900-02 and g-900-03, following guard-9001 and the "
                 "precedent in rb-9001.")
FULL_SHA = "a5746b9656c0ffee1234567890abcdef12345678"


def _crv():
    import importlib.util
    spec = importlib.util.spec_from_file_location("crv_g37526", PRODUCER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_attested_citations_release_an_approve_that_is_refused_without_them(tmp_path):
    """The WITH/WITHOUT pair on the canonical entry point (guard-4869): the flag
    must change the outcome on the surface reviewers actually call."""
    src = tmp_path / "citing.txt"
    src.write_text(CITING_SOURCE, encoding="utf-8")
    base = ["--goal", "g-cite", "--reviewer", "peer", "--closer", "alpha",
            "--source-file", str(src),
            "--artifact-file", str(_fixture(tmp_path, ["g-900-02", "g-900-03"])),
            "--approve"]

    without = _run(tmp_path, *base)
    assert without.returncode == 1, without.stdout + without.stderr
    assert "REFUSING to write APPROVE" in without.stderr

    with_ = _run(tmp_path, *base,
                 "--citation", "guard-9001=the rule the fix follows",
                 "--citation", "RB-9001=precedent cited, not a deliverable",
                 "--citation", "g-999-99=not in the diff at all")
    assert with_.returncode == 0, with_.stdout + with_.stderr
    payload = json.loads(with_.stdout)
    fid = payload["fidelity"]
    assert payload["verdict"] == "APPROVE" and fid["passed"] is True
    assert fid["missing"] == []
    assert fid["citations_attested"] == {
        "guard-9001": "the rule the fix follows",
        "rb-9001": "precedent cited, not a deliverable"}
    assert fid["citations_unmatched"] == ["g-999-99"]
    # guard-3743: missing + attested reproduces the pre-attestation miss.
    assert sorted(fid["missing"] + list(fid["citations_attested"])) == \
        sorted(set(fid["source_entities"]) - set(fid["artifact_entities"]))
    # An attestation is always SAID, never a silent exemption.
    assert any("ATTESTED" in f and "guard-9001" in f for f in payload["findings"])
    # Ids are normalised inside source_fidelity, so an in-process caller agrees.
    assert _crv().source_fidelity(CITING_SOURCE, "g-900-02 g-900-03",
                                  {"GUARD-9001": "r", "RB-9001": "r"})["passed"] is True


def test_attestation_is_REFUSED_under_the_substitution_signature(tmp_path):
    """The founding shape, 6 missing and 6 invented: attesting every missing id
    as a 'citation' must still be refused — it cannot launder a substitution."""
    missing = sorted(set(SOURCE_ENTITIES) - set(ARTIFACT_ENTITIES))
    cites = [a for m in missing for a in ("--citation", f"{m}=only a citation")]
    r = _run(tmp_path, "--goal", "g-subst", "--reviewer", "peer", "--closer", "alpha",
             "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
             "--approve", "--write", *cites)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSING to write APPROVE" in r.stderr
    assert "attestation REFUSED" in r.stderr
    assert not _verdict_file(tmp_path, "g-subst").exists()

    fid = _crv().source_fidelity(COACH_SOURCE, " ".join(ARTIFACT_ENTITIES),
                                 {m: "only a citation" for m in missing})
    assert fid["substitution_signature"] is True and fid["passed"] is False
    assert fid["citations_refused"] == missing
    assert fid["missing"] == missing and "citations_attested" not in fid


def test_a_short_sha_and_the_full_sha_it_prefixes_are_one_identity():
    """Both directions match, and named_entities itself is UNCHANGED — the
    identity lives in the diff, because the tier classifier shares the regex."""
    crv = _crv()
    short = FULL_SHA[:7]
    for src, art in ((f"shipped {FULL_SHA}", f"landed {short}"),
                     (f"shipped {short}", f"landed {FULL_SHA}")):
        fid = crv.source_fidelity(src, art)
        assert fid["passed"] is True, fid
        assert fid["missing"] == [] and fid["invented"] == []
        assert len(fid["sha_identity"]) == 1
    assert named_entities(f"{short} {FULL_SHA}") == {short, FULL_SHA}


def test_sha_identity_does_not_match_numbers_or_ambiguous_prefixes():
    crv = _crv()
    # A 7-digit run "prefixing" a date is not an abbreviation.
    fid = crv.source_fidelity("on 2026092", "on 20260924")
    assert fid["missing"] == ["2026092"] and "sha_identity" not in fid
    # A prefix of two DIVERGING shas identifies neither — from either end, so
    # the record never pairs a token it also reports missing.
    a, b = "abcdef1" + "0" * 33, "abcdef1" + "1" * 33
    fid = crv.source_fidelity("cut abcdef1", f"{a} and {b}")
    assert fid["missing"] == ["abcdef1"] and fid["passed"] is False
    assert fid["invented"] == [a, b] and "sha_identity" not in fid


def test_sha_identity_resolves_against_the_whole_other_side():
    """The fresh-eyes shapes (msg-20260926-055210-zeta-3180): a full sha present
    on BOTH sides, several abbreviations of one sha, and an all-digit prefix.
    Each is one identity; resolving only against the set-difference, or
    demanding a unique pair, failed all but the last."""
    crv = _crv()
    short, short8 = FULL_SHA[:7], FULL_SHA[:8]
    for src, art in ((f"see {short} ({FULL_SHA})", f"landed {FULL_SHA}"),
                     (f"see {short} and {short8}", f"landed {FULL_SHA}"),
                     (f"see {FULL_SHA}", f"landed {short} and {short8}"),
                     ("at 1234567", "at 1234567" + "a" * 33)):
        fid = crv.source_fidelity(src, art)
        assert fid["passed"] is True and fid["invented"] == [], (src, art, fid)


@pytest.mark.parametrize("bad", ["guard-9001", "guard-9001=", "=a reason",
                                 "guard-9001=two\nlines"])
def test_a_malformed_citation_is_refused(tmp_path, bad):
    r = _run(tmp_path, "--goal", "g-bad", "--reviewer", "peer", "--closer", "alpha",
             "--source-text", CITING_SOURCE, "--artifact-text", "g-900-02 g-900-03",
             "--approve", "--citation", bad)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "one-line role reason" in r.stderr   # the usage line alone names --citation


# ─── : the substitution signature is the shape KIND BY KIND ──────────
#
# The signature tested only the totals, so an outcome note that adds as many
# evidence ids as its source cites met it by coincidence, and the refused
# attestation left sound closes unrecordable. Each case is a measured diff
# (missing, invented): equal totals, unequal kinds.

COINCIDENCES = {
    # bravo, cc-05, 2026-09-28. The reviewed goal's own id is among the invented.
    "g-326-1040": (["g-326-394", "g-326-991", "g-335-1623", "g-358-220",
                    "guard-1270", "guard-5389", "guard-5514"],
                   ["20260924", "g-115-7301", "g-326-1040", "g-326-594",
                    "g-326-983", "guard-1450", "guard-724"]),
    # bravo, cc-05, 2026-09-28; its ledger finding names the coincidence.
    "g-115-11101": (["20260718", "g-115-2548", "g-115-2549"],
                    ["g-115-11101", "g-115-8433", "guard-1685"]),
    # zeta, cc-02, 2026-09-30. One sha in three spellings; the note does not give
    # its 40-character tail, so the zeros stand in for it.
    "g-335-1601": (["20260924", "9057016", "asp-335", "asp-370", "g-016-352",
                    "g-016-353", "g-016-360", "g-335-418"],
                   ["e3a5090", "e3a5090bad24", "e3a5090bad24dba4" + "0" * 24,
                    "g-335-1601", "g-335-1602", "0448512", "9c5cc235", "e1595dd"]),
    # bravo, cc-05, 2026-09-30.
    "g-335-1719": (["guard-3834", "guard-5389", "guard-7350", "g-369-378",
                    "g-374-408", "g-375-20", "sq-013", "13b1198", "20260930"],
                   ["91d7e2a", "bb75db2", "cfc5d04", "e885558", "e5db8860",
                    "562929f537b8", "g-335-1719", "g-335-1721", "g-335-1722"]),
    # echo, cc-03, 2026-10-01. The same KINDS on both sides, in other counts:
    # hex 2 against 3, goal ids 3 against 2.
    "g-335-1730": (["4ec78f5c6", "bc70b135c10395da", "g-016-408", "g-335-1707",
                    "g-374-397"],
                   ["20261001", "647438f", "9c6d0db", "g-335-1748", "g-335-1749"]),
}


def _coincidence_texts(goal):
    missing, invented = COINCIDENCES[goal]
    return "Per " + ", ".join(missing) + ".", "Done: " + ", ".join(invented) + "."


@pytest.mark.parametrize("goal", sorted(COINCIDENCES))
def test_equal_totals_over_unequal_kinds_are_not_a_substitution(goal):
    missing, invented = COINCIDENCES[goal]
    crv = _crv()
    # The predicate alone, on the measured diff with the equal totals the old
    # test fired on.
    fid = crv.source_fidelity(*_coincidence_texts(goal))
    assert sorted(fid["missing"]) == sorted(missing)
    assert sorted(fid["invented"]) == sorted(invented)
    assert len(fid["missing"]) == len(fid["invented"])
    assert fid["substitution_signature"] is False, fid
    # As main() calls it, with --goal: still clear, and the record still
    # reproduces the measured diff, the own id under self_reference (guard-3743).
    fid = crv.source_fidelity(*_coincidence_texts(goal), goal_id=goal)
    seen = fid["invented"] + ([fid["self_reference"]] if "self_reference" in fid else [])
    assert sorted(seen) == sorted(invented)
    assert fid["substitution_signature"] is False, fid


def test_a_coincidence_is_attestable_and_its_approval_producible(tmp_path):
    """Outcome 1 on the canonical entry point (guard-920): the reviewer of
    g-326-1040 attests the seven cited ids, and the APPROVE is produced. Before
    g-375-58 this call was refused, and every citation with it."""
    missing, _ = COINCIDENCES["g-326-1040"]
    source, artifact = _coincidence_texts("g-326-1040")
    cites = [a for m in missing for a in ("--citation", f"{m}=cited by the source, not a target")]
    r = _run(tmp_path, "--goal", "g-326-1040", "--reviewer", "peer", "--closer", "alpha",
             "--source-text", source, "--artifact-text", artifact, "--approve", *cites)
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    fid = payload["fidelity"]
    assert payload["verdict"] == "APPROVE" and fid["passed"] is True
    assert fid["counts_match"] is True            # the totals still agree
    assert sorted(fid["citations_attested"]) == sorted(missing)
    assert "citations_refused" not in fid
    assert fid["self_reference"] == "g-326-1040" and "g-326-1040" not in fid["invented"]


def test_the_founding_shape_still_fires_kind_by_kind():
    """Outcome 2, and the control for the narrowing above (guard-4166): the coach
    fixture swapped rb for rb, asp for asp, sq for sq and sig for sig, so every
    kind holds the same number on both sides. The signature fires, attestation
    is refused, and the finding names the shape. So does the smallest such swap,
    one goal id for one."""
    crv = _crv()
    missing = sorted(set(SOURCE_ENTITIES) - set(ARTIFACT_ENTITIES))
    fid = crv.source_fidelity(COACH_SOURCE, " ".join(ARTIFACT_ENTITIES),
                              {m: "only a citation" for m in missing})
    assert fid["substitution_signature"] is True and fid["passed"] is False
    assert fid["citations_refused"] == missing
    assert any("every kind (asp 2, rb 2, sig 1, sq 1)" in f
               for f in crv.fidelity_findings(fid)), crv.fidelity_findings(fid)
    one = crv.source_fidelity("Close g-900-02.", "Closed g-900-09.",
                              {"g-900-02": "only a citation"})
    assert one["substitution_signature"] is True
    assert one["citations_refused"] == ["g-900-02"]


def test_an_artifact_naming_its_own_goal_cannot_hide_a_substitution():
    """115 of the 163 ledger reviews named their own goal in the artifact only.
    Counted as invented, that one id unbalances the goal kind and the founding
    shape stops firing. Recorded as self_reference, it fires."""
    crv = _crv()
    artifact = "Closing g-012-90: " + " ".join(ARTIFACT_ENTITIES)
    hidden = crv.source_fidelity(COACH_SOURCE, artifact)
    assert hidden["substitution_signature"] is False and "g-012-90" in hidden["invented"]
    fid = crv.source_fidelity(COACH_SOURCE, artifact, goal_id=" G-012-90 ")
    assert fid["substitution_signature"] is True
    assert fid["self_reference"] == "g-012-90" and "g-012-90" not in fid["invented"]


# ─── : the closer's own Body sid is a self-reference, not invented ──
#
# Every worker close appends 'Auto-signed: <agent> worker Body <sid8>, hostname
# <host>' to its outcome note, so the artifact carries the closer's own session
# id. Under the  predicate it counted as invented, and with one hex
# citation the source never carried, the two hex kinds balanced into a whole
# substitution signature and vetoed every approval of a sound close. The live
# case  (zeta, cc-02, 2026-11-29): missing [20237597, ],
# invented [bd98eded, ] — none of the four a replaced identity.

# The  source: the two identities the close's own artifact never
# carries — the Search Console message type (hex) and alert-sweep's
# address-redaction placeholder (g id) — plus the goal's own id.
_16192_SOURCE = (
    "Forwarded email: Search Console message type 20237597 (WNC-20237597) under "
    "the redaction placeholder g-115-12959. Close g-115-16192 once both are "
    "handled."
)
# The artifact: a different inbox drain id (the one the note names) and the
# closer's own Auto-signed line — the 8-hex Body id of the worker that closed.
_16192_ARTIFACT = (
    "OUTCOME NOTE of g-115-16192: OUTCOME 1: MET — inbox drain g-115-1538 run.\n"
    "Auto-signed: alpha worker Body bd98eded, hostname cc-15."
)
_CLOSER_SID = "bd98eded-f469-42b6-bf1d-5ae1000bf3e8"


def test_closer_sid_prefix_in_the_artifact_is_not_invented(tmp_path):
    """The live case, measured: with the closer's sid supplied, the Auto-signed
    hex token leaves ``invented`` and the whole-profile signature no longer
    fires — while the founding fixture (same kind profile, no closer sid) still
    fires, so the exemption cannot be a general narrowing."""
    crv = _crv()
    # Without closer_sids the shipped shape, the brief's measured diff: one hex
    # missing (20237597) and one g-id missing () against one hex
    # invented (bd98eded) and one g-id invented () — kinds balanced,
    # so the signature fires.
    base = crv.source_fidelity(_16192_SOURCE, _16192_ARTIFACT,
                               goal_id="g-115-16192")
    assert sorted(base["missing"]) == ["20237597", "g-115-12959"]
    assert sorted(base["invented"]) == ["bd98eded", "g-115-1538"]
    assert base["substitution_signature"] is True

    # With the closer's sid: bd98eded is the closer's own Body id in the note,
    # recorded under closer_self_reference, out of invented. The profile is then
    # {hex 1, g 1} missing against {g 1} invented — unbalanced, no signature.
    fid = crv.source_fidelity(_16192_SOURCE, _16192_ARTIFACT,
                              goal_id="g-115-16192", closer_sids=[_CLOSER_SID])
    assert sorted(fid["missing"]) == ["20237597", "g-115-12959"]
    assert sorted(fid["invented"]) == ["g-115-1538"]
    assert fid["closer_self_reference"] == ["bd98eded"]
    assert fid["substitution_signature"] is False
    # The founding fixture — same kind profile, but the invented hex is NOT a
    # closer self-reference — still fires. The exemption is per-token.
    founder = crv.source_fidelity(COACH_SOURCE, " ".join(ARTIFACT_ENTITIES),
                                  closer_sids=[_CLOSER_SID])
    assert founder["substitution_signature"] is True


def test_closer_sid_exemption_matches_both_directions_and_normalises():
    """Matching is a plain prefix relation between token and sid in EITHER
    direction, case- and whitespace-insensitive on the sid side — the same
    normalisation the diff applies everywhere else."""
    crv = _crv()
    # Source carries the hex citation and the g id; the artifact carries the g id
    # plus the closer's token, so the only invented tokens are hex. (The entity
    # regex is lowercase-only, so the ARTIFACT token is lower; the normalisation
    # under test is on the closer_sids side: upper and padded.)
    src = "cut 20237597 and g-115-1538"
    fid = crv.source_fidelity(src, "closed g-115-1538 and bd98eded",
                              closer_sids=["  " + _CLOSER_SID.upper() + "  "])
    assert fid["closer_self_reference"] == ["bd98eded"]
    assert fid["invented"] == [] and fid["missing"] == ["20237597"]
    # A SUFFIX of the sid is not a prefix relationship and stays invented.
    fid2 = crv.source_fidelity(src, "closed g-115-1538 and 5ae1000bf3e8",
                               closer_sids=[_CLOSER_SID])
    assert "5ae1000bf3e8" in fid2["invented"]
    assert "closer_self_reference" not in fid2
    # The other direction: the sid arrives abbreviated and the ARTIFACT token
    # holds it as a prefix (t.startswith(s)). Same identity, exempted.
    fid3 = crv.source_fidelity(src, "closed g-115-1538 and bd98edab",
                               closer_sids=["bd98ed"])
    assert fid3["closer_self_reference"] == ["bd98edab"]
    assert fid3["invented"] == []


# The  raw diff as stored (reviewed 2026-10-16): the artifact named
# its own goal (self_reference), one sibling goal (), one ledger hex
# (dc7944efc850…) and the closer's Body id as an 8-hex prefix (c2503cad); the
# source carried one hex citation (f24f293101) and one goal id ()
# neither of which is a deliverable, plus the closer's full 40-hex sid — the
# identity that makes c2503cad the signer's own, not a produced one. The raw
# diff to the signature is then missing [f24f293101 (hex),  (g)]
# against invented [c2503cad (hex), dc7944efc850… (hex),  (g)] —
# kind profiles {hex:1, g:1} against {hex:2, g:1}, unbalanced, so the shipped
# predicate reads False (and the stored verdict agrees). But c2503cad is a
# prefix of the closer's own 40-hex Body sid, so the exemption records it under
# closer_self_reference and the post-exemption invented becomes
# {dc7944efc850… (hex),  (g)} — exactly the missing profile, which
# would MANUFACTURE a substitution signature the raw diff never had.
_10655_SOURCE = (
    "Precedent: the sibling fix cited commit f24f293101 and goal g-115-8060 for "
    "the all-peers-unreachable measurement. Goal g-115-4442 also appears. "
    "guard-1006, guard-1041, guard-4425 and guard-6701 all clear. "
    "Close g-115-10655."
)
_10655_ARTIFACT = (
    "OUTCOME NOTE of g-115-10655: OUTCOME 1: MET — goal g-115-3329's gap closed; "
    "guard-1006, guard-1041, guard-4425 and guard-6701 all clear; g-115-4442 "
    "verified.\n"
    "Auto-signed: alpha worker Body c2503cad, hostname zc-08. "
    "Ledger row dc7944efc850561ea57fc55faa9a6979a2239e03 recorded."
)
_10655_CLOSER_SID = "c2503cad7f0b4ce6aaddff50b4dce84a"


def test_the_closer_sid_exemption_never_manufactures_a_signature():
    """The residual edge, measured on  (stored 2026-10-16): the
    closer's own Body sid is exempted per token, and that exemption must never
    be able to CREATE a substitution signature. The raw diff is kind-unbalanced
    ({hex:1, g:1} missing vs {hex:2, g:1} invented); removing the signer's own
    hex token would balance the profiles into a whole signature that never
    existed. The signature therefore requires the balance to be ROBUST to the
    self-reference treatment — the kind profile of missing matches BOTH the
    post-exemption invented AND the raw invented (the signing id counted)."""
    crv = _crv()
    # No closer sid: the raw diff, exactly as the shipped predicate reads it.
    # The source carries no c2503cad-family token, so the 8-hex c2503cad in the
    # Auto-signed line is invented with no sha partner to resolve it: raw
    # invented = {c2503cad (hex), dc7944… (hex),  (g)} against raw
    # missing = {f24f293101 (hex),  (g)} — kind-unbalanced
    # {hex:2, g:1} vs {hex:1, g:1}, so the shipped predicate reads False (and
    # the stored verdict agrees).
    raw = crv.source_fidelity(_10655_SOURCE, _10655_ARTIFACT,
                              goal_id="g-115-10655")
    assert sorted(raw["missing"]) == ["f24f293101", "g-115-8060"]
    assert sorted(raw["invented"]) == ["c2503cad",
                                       "dc7944efc850561ea57fc55faa9a6979a2239e03",
                                       "g-115-3329"]
    assert raw["substitution_signature"] is False

    # With the closer's sid: c2503cad is the closer's own Body id (a prefix of
    # the 40-hex sid), recorded under closer_self_reference and out of
    # invented. The post-exemption invented becomes {dc7944… (hex),
    #  (g)} — exactly the missing profile {hex:1, g:1} — but the
    # signature still does not fire, because the balance only appears once the
    # signer's own token is removed (the raw diff was unbalanced).
    fid = crv.source_fidelity(_10655_SOURCE, _10655_ARTIFACT,
                              goal_id="g-115-10655",
                              closer_sids=[_10655_CLOSER_SID])
    assert fid["closer_self_reference"] == ["c2503cad"]
    assert sorted(fid["invented"]) == ["dc7944efc850561ea57fc55faa9a6979a2239e03",
                                       "g-115-3329"]
    assert fid["substitution_signature"] is False

    # Control (guard-4166): a genuine substitution whose post-exemption profile
    # balances STILL fires — the robustness check is not a general narrowing.
    one = crv.source_fidelity("Close g-900-02.", "Closed g-900-09.",
                              {"g-900-02": "only a citation"})
    assert one["substitution_signature"] is True


# ─── : a REJECT of a sanctioned deferral is told so (guard-7517) ─────
#
# guard-7517 sanctions a completed close whose row reads `OUTCOME n: NOT MET —
# <gap>; deferred to <goal-id>` while that goal is live. Reviewers rejected that
# row twice (-a, then ), because nothing said so at verdict
# time. The fixture keeps 's shape: one NOT MET row deferred to
# , between two MET rows.

DEFERRAL_NOTE = (
    "OUTCOME 1: MET — the purge left 0 rows under the account's partition "
    "(run log at 14:11Z).\n\n"
    "OUTCOME 2: NOT MET — a write from a second device still recreates the row "
    "after a finished deletion; deferred to g-335-1722.\n\n"
    "OUTCOME 3: MET — 86 rows counted at about 14:05Z.\n")
ADVISORY = "ADVISORY (guard-7517)"


def test_a_reject_of_a_live_deferral_is_advised_before_the_write_and_only_then(
        tmp_path, monkeypatch, capsys):
    """Both outcomes of  on one input. A live carrier: the advisory names
    the row, the carrier and its status on stderr, on the read-only probe and
    before a REJECT is written, and the REJECT is still written, because the
    advisory never refuses. A terminal or unresolvable carrier: silence. The
    silence counts as evidence only because the same input fires a few lines
    earlier (guard-4166)."""
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    store = {}
    monkeypatch.setattr(m._gate(), "load_goal",
                        lambda gid, source: {"status": store[gid]} if gid in store else {})
    before_write = []
    real_write = m.write_verdict

    def spy(goal_id, payload):
        before_write.append(capsys.readouterr().err)
        return real_write(goal_id, payload)
    monkeypatch.setattr(m, "write_verdict", spy)

    def review(*extra):
        return m.main(["--goal", "g-9-9", "--reviewer", "peer",
                       "--source-text", "Purge the account's rows; no device may recreate one.",
                       "--artifact-text", DEFERRAL_NOTE, *extra])

    store["g-335-1722"] = "in-progress"
    assert review("--reject", "--write") == 3
    said = [line for line in before_write[-1].splitlines() if ADVISORY in line]
    assert len(said) == 1, before_write[-1]
    assert "OUTCOME 2 is NOT MET" in said[0]
    assert "deferred to g-335-1722, which is live (in-progress)" in said[0]
    assert _latest_verdict(tmp_path, "g-9-9")["verdict"] == "REJECT"
    # The documented REJECT writes in the same call, so the read-only probe, where
    # the reviewer decides, must say it too. So does a dry run.
    assert review() == 2
    assert ADVISORY in capsys.readouterr().err
    assert review("--reject") == 3
    assert ADVISORY in capsys.readouterr().err

    for terminal in ("completed", "skipped", None):        # None: no record in the store
        store.pop("g-335-1722", None)
        if terminal:
            store["g-335-1722"] = terminal
        assert review("--reject", "--write") == 3
        assert ADVISORY not in before_write[-1] + capsys.readouterr().err, terminal
    assert len(_entries(tmp_path, "g-9-9")) == 4           # every REJECT was written


def test_the_rest_of_the_owners_ask_on_a_parked_goal_gets_no_advisory(tmp_path, monkeypatch, capsys):
    """The advisory tells a reviewer that the deferral is sanctioned. The close gate refuses this one."""
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    goals = {"g-335-1722": {"status": "candidate"}, "g-9-9": {"origin_signal": "user_directive"}}
    monkeypatch.setattr(m._gate(), "load_goal", lambda gid, source: goals.get(gid, {}))
    probe = ["--goal", "g-9-9", "--reviewer", "peer", "--source-text", "Purge the account's rows.",
             "--artifact-text", DEFERRAL_NOTE]
    assert m.main(probe) == 2
    assert ADVISORY not in capsys.readouterr().err
    goals["g-9-9"] = {"origin_signal": "investigate:x"}    # control: a parked goal holds anybody else's
    assert m.main(probe) == 2
    assert ADVISORY in capsys.readouterr().err


def test_the_carrier_is_the_whole_id_after_deferred_to(monkeypatch):
    """guard-2414: a lettered child is its own goal, so the lookup asks for
    g-335-1697-b and not its parent. The id read is the one after "deferred to",
    not the first id in the row. A MET row is never a deferral."""
    m = _producer_module()
    asked = []
    monkeypatch.setattr(m._gate(), "load_goal",
                        lambda gid, source: asked.append(gid) or {"status": "pending"})
    out = m.deferral_advisories(
        "OUTCOME 4: NOT MET — g-335-1719's gap; deferred to g-335-1697-b.")
    assert asked == ["g-335-1697-b"]
    assert len(out) == 1 and "OUTCOME 4 is NOT MET" in out[0]
    asked.clear()
    assert m.deferral_advisories("OUTCOME 1: MET — 3 rows; deferred to g-335-1722.") == []
    assert asked == []


# ─── : reviewer prose from a file ─────────────────────────────────

SHELL_PROSE = "ran `ls $HOME` and the reviewer's note (it's \"verbatim\") \\n stays"


def _dry(tmp_path: Path, *extra):
    return _run(tmp_path, "--goal", "g-9-1", "--reviewer", "rev",
                "--source-file", str(_source(tmp_path)),
                "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES[:10])),
                "--reject", *extra)


def _payload(proc) -> dict:
    out = json.loads(proc.stdout)
    out.pop("reviewed_at", None)
    return out


def test_text_json_gives_the_same_verdict_as_the_command_line(tmp_path):
    cite = "rb-7704=cited as precedent, `not` a $deliverable"
    spec = tmp_path / "text.json"
    spec.write_text(json.dumps({"check": [SHELL_PROSE], "finding": [SHELL_PROSE + "\nline 2"],
                                "citation": [cite]}), encoding="utf-8")
    from_argv = _dry(tmp_path, "--check", SHELL_PROSE, "--finding", SHELL_PROSE + "\nline 2",
                     "--citation", cite)
    from_file = _dry(tmp_path, "--text-json", str(spec))

    assert from_file.returncode == from_argv.returncode == 3, from_file.stderr
    got = _payload(from_file)
    assert got == _payload(from_argv)
    assert SHELL_PROSE in got["checks"]
    assert SHELL_PROSE + "\nline 2" in got["findings"]


def test_text_json_prose_is_written_verbatim(tmp_path):
    spec = tmp_path / "text.json"
    spec.write_text(json.dumps({"check": [SHELL_PROSE], "finding": [SHELL_PROSE]}),
                    encoding="utf-8")
    proc = _dry(tmp_path, "--text-json", str(spec), "--write")

    assert proc.returncode == 3, proc.stderr
    entry = _latest_verdict(tmp_path, "g-9-1")
    assert SHELL_PROSE in entry["checks"] and SHELL_PROSE in entry["findings"]


@pytest.mark.parametrize("body", [
    "not json", '["a"]', '{"checks": ["a"]}', '{"check": "a"}', '{"finding": [1]}',
])
def test_text_json_refuses_a_shape_it_would_drop_silently(tmp_path, body):
    spec = tmp_path / "text.json"
    spec.write_text(body, encoding="utf-8")
    proc = _dry(tmp_path, "--text-json", str(spec), "--write")

    assert proc.returncode == 2 and "--text-json" in proc.stderr
    assert not _verdict_file(tmp_path, "g-9-1").exists()


def test_an_included_node_leaves_no_id_fragment_in_the_record(tmp_path):
    """: an included tree node's front matter carries session,
    account and run ids. The record keeps none of their pieces, and the diff
    reads the same as with placeholders in their place."""
    ids = ("session_id: 1a2b3c4d-5e6f-4a1b-9c8d-0e1f2a3b4c5d\n"
           "account: 123456789012\nrun: 1797954963016\n")
    rows = "\n".join(f"- {e}: done" for e in ARTIFACT_ENTITIES)
    payloads = {}
    for name, front in (("ids", ids), ("plain", "session_id: X\naccount: X\nrun: X\n")):
        out = tmp_path / name
        out.mkdir()
        art = out / "node.md"
        art.write_text(f"---\n{front}---\n{rows}\n", encoding="utf-8")
        r = _run(out, "--goal", "coach", "--reviewer", "peer",
                 "--source-file", str(_source(tmp_path)),
                 "--artifact-file", str(art), "--reject", "--write")
        assert r.returncode == 3, r.stdout + r.stderr
        payloads[name] = (out / "audit-reports" / "close-reviews"
                          / "coach.json").read_text(encoding="utf-8")
    with_ids, control = (json.loads(payloads[n])[-1]["fidelity"]
                         for n in ("ids", "plain"))
    assert with_ids == control
    assert not re.search(r"1a2b3c4d|0e1f2a3b4c5d|\d{10,}", payloads["ids"])


# ─── : the record carries no identifiers ────────────────────────────

LEAK_SID = "5af0e472-1111-4222-8333-944455556666"
LEAKY = (f"closed by {LEAK_SID[:8]}, run 123456789012, probe@example.invalid, "
         "0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9")


def test_a_write_holding_identifiers_is_refused_and_names_no_value(tmp_path, monkeypatch,
                                                                   capsys):
    m = _producer_module()
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    record = {"id": "g-9-9", "completed_by": "alpha", "completed_by_sid": LEAK_SID}
    monkeypatch.setattr(m._gate(), "load_goal", lambda gid, source: dict(record))
    clean = ["--goal", "g-9-9", "--reviewer", "peer", "--source-file", str(_source(tmp_path)),
             "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)), "--reject"]
    leaky = clean + ["--finding", LEAKY]

    assert m.main(leaky + ["--write"]) == 1
    assert not _verdict_file(tmp_path, "g-9-9").exists()
    err = capsys.readouterr().err
    assert "findings[" in err
    for cls in ("sid=1", "uuid=1", "email=1", "num=1"):
        assert cls in err, cls
    for value in (LEAK_SID[:8], "123456789012", "probe@example", "0b1c2d3e"):
        assert value not in err, value

    assert m.main(leaky) == 3                       # a dry run warns and still reports
    out, err = capsys.readouterr()
    assert "holds identifiers" in err and json.loads(out)["verdict"] == "REJECT"

    assert m.main(leaky + ["--write", "--allow-identifiers", "fixture"]) == 3
    assert _latest_verdict(tmp_path, "g-9-9")["identifiers_allowed"] == "fixture"

    # The closer's session id in the closer fields is by design and refuses nothing.
    capsys.readouterr()
    assert m.main(clean + ["--write"]) == 3
    stored = _latest_verdict(tmp_path, "g-9-9")
    assert stored["completed_by_sid"] == LEAK_SID and "identifiers_allowed" not in stored
    assert "(read back, 2 entries)" in capsys.readouterr().out


@pytest.mark.parametrize("left_on_disk", ["[]", "{"])      # entry missing; ledger unreadable
def test_a_write_that_does_not_read_back_is_reported_and_fails(tmp_path, monkeypatch, capsys,
                                                             isolated_producer, left_on_disk):
    m, _slept = isolated_producer
    ledger = tmp_path / "lost.json"
    monkeypatch.setattr(m, "write_verdict",
                        lambda goal_id, payload: (ledger.write_text(left_on_disk), ledger)[1])
    assert m.main(["--goal", "g-9-9", "--reviewer", "peer",
                   "--source-file", str(_source(tmp_path)),
                   "--artifact-file", str(_fixture(tmp_path, ARTIFACT_ENTITIES)),
                   "--reject", "--write"]) == 1
    out, err = capsys.readouterr()
    assert "did not read back" in err and "written ->" not in out
