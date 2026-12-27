"""Pins verify-preflight (): one call runs a goal's mechanical verify checks.

It replaces separate model calls with one script, so the things that must not
change are pinned here:

- EACH INCLUDED CHECK'S REFUSAL STILL REFUSES through the pre-flight. Every
  refusal is produced by the REAL gate CLI on a tmp fixture (guard-920: the
  production call shape), and each is paired with a control on the same fixture
  that passes (guard-1082), so a FAIL here is the gate's refusal and not a usage
  error or a crash.
- A check that did not apply reads SKIPPED, and a gate that could not run reads
  ERROR. Neither is ever a PASS (guard-5501); a Q4 "skipped" is not a pass.
- The state writes the replaced skill steps made are still made, with the same
  keys and diary text (guard-1867), and none lands on a checkpoint that anchors
  another goal.
- An artifact last modified before the unit's claim is WARNED about and never
  refused, and a claim time that cannot be read for this goal reads "currency not
  checked", never current. Only the mtime is compared, so file names play no part.

- The carrier side of the close is read before the close asks (g-115-15631): the deferred-outcomes line is
  gates.deferred_outcomes.evaluate on the stored record, FAIL naming each unaddressed entry and PASS once each
  has its disposition, and it never runs the status write.

- A skipped close owes no evidence table (g-378-18265): --status skipped is passed to the gate, the table line reads
  SKIPPED with the gate's own reason and never PASS, and no table fix or NOT MET release is printed. Each result is
  paired with the same note judged as a completed close, which still FAILs.

- A blocked close runs no closure-evidence gate, as iteration-close.sh runs none, and neither a blocked nor a skipped
  close is judged on the completed-only checks: deferred-outcomes, cited-commits, fidelity (g-378-18780).

- A promised follow-up names its carrier (g-378-19396): the promise-ids line FAILs a note, or a cited page this unit
  wrote since its claim, that says a goal is not filed yet or an ask is on the board with no id of its kind beside
  it. The same text in a page this unit did not write, an id the store does not hold and a lookup that did not run
  are warnings, never a FAIL.

- Record mode (--record-q2 / --record-q3) makes the writes the skill's On Q2 PASS and On Q3 assessed steps typed by
  hand, the same keys, rows and order through the same wrappers, runs no check and prints no verdict. A checkpoint
  anchoring another goal is left alone and a missing one keeps nothing, each said on a "not written" line and never
  counted as made; a failed write is rc 4 and its own WRITE FAILED line.

- A refused file-state claim prints evidence that passes for a file that is there, and the gate refuses what it
  refused before; --summary takes the closure note's text itself, as the close scripts do (g-391-398).

The harness runs the real gates and records the writes instead of making them,
so no test touches a live checkpoint, diary or working memory.
"""
from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import re
import shlex
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402

_spec = importlib.util.spec_from_file_location("verify_preflight", CORE_SCRIPTS / "verify-preflight.py")
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

GOAL = {"id": "g-1-1", "verification": {"outcomes": ["the widget builds"]}}
GOOD_NOTE = "OUTCOME 1: MET — build 42 green, sha 1a2b3c4d."
BAD_NOTE = "done, all good"
GENUINE_FAIL = {"type": "file_check", "path": "no-such-file-zzz-g37548"}
PASSING = {"type": "file_check", "path": "CLAUDE.md"}
UNEVALUATABLE = {"type": "code_check", "target": "x"}
UNCITED = "Widget Industries employs 12,000 people across its plants.\n"
CITED_UNRESOLVABLE = ("Acme Corporation reported revenue of 4.2 billion in 2024,\n"
                      "per https://example.invalid/some-url.\n")
# Per-session scratch paths, built from the dir name the advisory's predicate reads.
from _paths import SESSIONS_DIRNAME  # noqa: E402
from gates.deferred_outcomes import evaluate as gate_evaluate  # noqa: E402
SCRATCH = f"agents/charlie/{SESSIONS_DIRNAME}/57c55134e5b5429cbfa2dbd142b9574d/scratch/run.log"
PROBE_OUT = f"agents/charlie/{SESSIONS_DIRNAME}/57c55134e5b5429cbfa2dbd142b9574d/scratch/probe.out"
CLAIMED = "2026-10-05T00:44:08"  # a checkpoint's selected_at: naive UTC


class Harness:
    """A pre-flight Runner. Gates run for real against tmp fixtures; the writes
    (checkpoint, diary, working memory) are recorded, never made."""

    def __init__(self, tmp_path, note=GOOD_NOTE, checks=(), anchor="g-1-1", overrides=None,
                 selected_at=None, deferred=None):
        self.tmp = tmp_path
        self.checks = list(checks)
        self.anchor = anchor
        self.selected_at = selected_at    # the checkpoint's claim time; absent when None
        self.overrides = overrides or {}  # script name -> (rc, stdout, stderr)
        self.calls = []                   # (script name, argv, stdin)
        world, meta = tmp_path / "world", tmp_path / "meta"
        (world / "knowledge").mkdir(parents=True, exist_ok=True)
        meta.mkdir(exist_ok=True)
        self.goal_json = tmp_path / "goal.json"
        self.goal_json.write_text(json.dumps({**GOAL, "outcome_note": note}), encoding="utf-8")
        # The stored record the per-goal query returns: it carries a full-record canary (verification).
        self.record = {**GOAL, "status": "in-progress", "outcome_note": note,
                       **({"deferred_outcomes": deferred} if deferred is not None else {})}
        self.env = {**os.environ, "MIND_WORLD": str(world), "MIND_META": str(meta),
                    "MIND_AGENT": "testagent", "STORAGE_BACKEND": "local",
                    "CLOSURE_EVIDENCE_LEDGER_DIR": str(tmp_path), "MIND_SID": "no-such-session"}

    def _real(self, argv, stdin=None):
        p = subprocess.run(argv, input=stdin, capture_output=True, text=True, encoding="utf-8",
                           cwd=str(PROJECT_ROOT), env=self.env, timeout=120)
        return p.returncode, p.stdout, p.stderr

    def __call__(self, argv, stdin=None):
        name = Path(argv[1]).name
        self.calls.append((name, list(argv), stdin))
        if name in self.overrides:
            return self.overrides[name]
        if name == "verify-check-eval.sh":
            # The production call looks the goal up; the real CLI's --checks mode
            # evaluates the fixture's checks[] and prints the same document.
            return self._real([sys.executable, str(CORE_SCRIPTS / "verify-check-eval.py"),
                               "--checks", json.dumps(self.checks), "--all"])
        if name == "closure-evidence-gate.py":
            return self._real(list(argv) + ["--goal-json", str(self.goal_json)], stdin)
        if name == "aspirations-query.sh":
            return 0, json.dumps([self.record]), ""
        if name in ("positive-state-gate.py", "q4-provenance-sample.sh"):
            return self._real(list(argv))
        if name == "loop-state-save.sh" and argv[2] == "read":
            cp = {"goal_id": self.anchor, **({"selected_at": self.selected_at} if self.selected_at else {})}
            return (0, json.dumps(cp), "") if self.anchor else (1, "null", "")
        if name in ("loop-state-save.sh", "execution-diary.sh", "wm-append.sh"):
            return 0, "", ""
        raise AssertionError(f"unexpected script {name}: {argv}")

    def writes(self, name):
        return [(a, s) for n, a, s in self.calls if n == name and not (n == "loop-state-save.sh"
                                                                       and a[2] == "read")]

    def checkpoint_sets(self):
        return [a[a.index("--set") + 1:] for a, _ in self.writes("loop-state-save.sh")]

    def diary(self):
        return [json.loads(s)["content"] for _, s in self.writes("execution-diary.sh")]

    def gaps(self):
        return [json.loads(s) for _, s in self.writes("wm-append.sh")]


def run(h, artifacts=(), **kw):
    return vp.preflight("g-1-1", "world", list(artifacts), run=h, **kw)


def art(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def stamp(path, iso):
    """Set a file's modification time to a naive-UTC ISO time, as a checkpoint states one."""
    t = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp()
    os.utime(path, (t, t))
    return str(path)


# ─── each included check's refusal still refuses, with a passing control ────

def test_a_failing_structured_check_refuses_and_a_passing_one_does_not(tmp_path):
    r = run(Harness(tmp_path, checks=[GENUINE_FAIL, PASSING]))
    assert (r["results"]["checks"]["state"], r["rc"]) == ("FAIL", 3)
    assert r["results"]["checks"]["findings"] == ["check 1 (file_check): found 0, need 1"]
    r = run(Harness(tmp_path, checks=[PASSING]))
    assert (r["results"]["checks"]["state"], r["rc"]) == ("PASS", 0)


def test_an_unevaluatable_check_is_skipped_not_failed_and_no_checks_is_skipped(tmp_path):
    r = run(Harness(tmp_path, checks=[UNEVALUATABLE]))
    assert (r["results"]["checks"]["state"], r["rc"]) == ("SKIPPED", 0)
    r = run(Harness(tmp_path, checks=[]))
    assert r["results"]["checks"]["state"] == "SKIPPED"
    assert "no structured checks" in r["results"]["checks"]["summary"]


def test_a_refused_closure_table_refuses_and_q1_fails_with_it(tmp_path):
    r = run(Harness(tmp_path, note=BAD_NOTE))
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"]) == ("FAIL", 3)
    assert any("no evidence table" in f for f in ce["findings"])
    assert r["results"]["q1"]["state"] == "FAIL"
    r = run(Harness(tmp_path, note=GOOD_NOTE))
    assert (r["results"]["closure-evidence"]["state"], r["results"]["q1"]["state"], r["rc"]) == (
        "PASS", "PASS", 0)


def test_a_missing_artifact_refuses_and_an_existing_one_passes(tmp_path):
    r = run(Harness(tmp_path), [str(tmp_path / "no-such-artifact.md")])
    assert (r["results"]["artifact"]["state"], r["results"]["q1"]["state"], r["rc"]) == (
        "FAIL", "FAIL", 3)
    r = run(Harness(tmp_path), [art(tmp_path, "tagged.md", "Plain prose with no entity facts.\n")])
    assert r["results"]["artifact"]["state"] == "PASS"
    # A directory is refused as well, and the finding says it is a directory, not that it is absent.
    r = run(Harness(tmp_path), [str(tmp_path)])
    assert r["results"]["artifact"]["state"] == "FAIL"
    assert r["results"]["artifact"]["findings"] == [f"{tmp_path}: a directory, not a file ({tmp_path})"]


def test_an_unread_file_claim_refuses_and_the_same_claim_with_its_read_passes(tmp_path):
    claim = "notes.md contains the plan"
    r = run(Harness(tmp_path), claim=claim, evidence="")
    ps = r["results"]["positive-state"]
    assert (ps["state"], r["results"]["q1"]["state"], r["rc"]) == ("FAIL", "FAIL", 3)
    assert ps["findings"] == ["not in the evidence: notes.md"]
    r = run(Harness(tmp_path), claim=claim, evidence="$ cat notes.md\n# the plan\n")
    assert (r["results"]["positive-state"]["state"], r["rc"]) == ("PASS", 0)
    r = run(Harness(tmp_path))
    assert r["results"]["positive-state"]["state"] == "SKIPPED"


def _as_the_shell_reads(remedy, folder):
    """What the shell, standing in folder, makes of each --evidence form a refusal prints, its blank filled with a word
    the files have."""
    forms = re.findall(r'--evidence ("\$\(.*?\)")', remedy)
    assert [f[:5] for f in forms] == ['"$(ls', '"$(gr'], remedy
    return [subprocess.run([BASH, "-c", "printf %s " + f.replace("<words you read in it>", "plan")], text=True,
                           capture_output=True, cwd=str(folder)).stdout for f in forms]


@pytest.mark.parametrize("folder, claim, artifact", [
    ("", "core/scripts/tests/test_verify_preflight.py contains the plan", False),
    ("", "{a} contains the plan", False),                # the gate's token has lost the leading slash
    ("", "a.md contains the plan", True),                # a bare name: the --artifact of that name
    ("it's mine", "a.md contains the plan", True),       # a path the shell would split
    ("", "{a} holds what {b} contains", False),
], ids=["a path in the Mind", "a whole path", "a bare name", "a quote and a blank in the path", "two files"])
def test_the_evidence_that_a_refused_claim_prints_is_taken(tmp_path, folder, claim, artifact):
    """A Mind passed the file's own text three times, once more to the gate itself, as the fix told it to. That text
    does not name the file, so nothing it had read could pass (g-391-398)."""
    d = tmp_path / folder
    d.mkdir(exist_ok=True)
    a, b = (Path(art(d, name, "the plan\n")).as_posix() for name in ("a.md", "b.md"))
    kw = {"artifacts": [b, a] if artifact else [], "claim": claim.format(a=a, b=b)}
    ps = run(Harness(tmp_path), **kw, evidence="the plan\n")["results"]["positive-state"]
    assert ps["state"] == "FAIL" and "a file's own text does not" in ps["remedy"], ps
    for evidence in _as_the_shell_reads(ps["remedy"], tmp_path):
        assert run(Harness(tmp_path), **kw, evidence=evidence)["results"]["positive-state"]["state"] == "PASS", evidence


@pytest.mark.parametrize("line", ["- [x] The lamp at the gate is lit", "**Lamps:** 5 [of 9]", r"C:\new, $5 a.b"])
@pytest.mark.parametrize("where", ["the refusal", "aspirations-verify", "agent-completion-report"])
def test_the_printed_grep_takes_a_line_as_the_file_has_it(tmp_path, where, line):
    """grep took a list item's dash for an option and a label's stars for a pattern, so the evidence was empty and the
    claim was refused again (the reader of PR 714). The two skills are where a Mind learns the call."""
    f = Path(art(tmp_path, "a.md", f"# the plan\n{line}\n")).as_posix()
    claim = f"{f} contains the plan"
    text = (run(Harness(tmp_path), claim=claim, evidence="x")["results"]["positive-state"]["remedy"]
            if where == "the refusal" else
            (CORE_SCRIPTS.parents[1] / ".claude" / "skills" / where / "SKILL.md").read_text(encoding="utf-8"))
    [form] = re.findall(r'--evidence ("\$\(grep .*?\)")', text)
    typed = re.sub(r"'<words[^>]*>'", lambda m: shlex.quote(line), form).replace("<file>", shlex.quote(f))
    evidence = subprocess.run([BASH, "-c", "printf %s " + typed], capture_output=True, text=True).stdout
    assert evidence.endswith(line), (typed, evidence)
    assert run(Harness(tmp_path), claim=claim, evidence=evidence)["results"]["positive-state"]["state"] == "PASS"


def test_the_printed_evidence_passes_no_file_that_is_not_there(tmp_path):
    """The gate's rule is as before: the claim needs output that names the file, and ls and grep give none here."""
    gone = (tmp_path / "gone.md").as_posix()
    claim = gone + " contains the plan"
    remedy = run(Harness(tmp_path), claim=claim, evidence="the plan\n")["results"]["positive-state"]["remedy"]
    typed, blanks = re.subn(r"<path of [^>]*gone\.md>", gone, remedy)
    assert blanks == 2, "no such file is known, so its place stays open"
    for evidence in _as_the_shell_reads(typed, tmp_path):
        assert run(Harness(tmp_path), claim=claim, evidence=evidence)["rc"] == 3, evidence
    two = [art(tmp_path, "a.md", "x"), art(tmp_path / "world", "a.md", "x")]
    for claim in ("agent-state is RUNNING", "a.md contains the plan"):      # no path in it, two artifacts of that name
        remedy = run(Harness(tmp_path), two, claim=claim, evidence="x")["results"]["positive-state"]["remedy"]
        assert remedy.count(f"<path of {claim.split()[0]}>") == 2, remedy


def test_the_gate_itself_says_what_evidence_passes(tmp_path):
    """The last of that Mind's four refusals came from the gate, called by hand: its reason said to probe again."""
    f = art(tmp_path, "a.md", "the plan\n")

    def gate(evidence):
        p = subprocess.run([sys.executable, str(CORE_SCRIPTS / "positive-state-gate.py"), "--evidence", evidence,
                            "--claim", "a.md contains the plan"], capture_output=True, text=True)
        return p.returncode, json.loads(p.stdout)["reason"]

    rc, reason = gate("the plan\n")
    assert rc == 1 and '"$(ls -l <file>)" does, the file\'s own text does not' in reason, reason
    listed = subprocess.run([BASH, "-c", 'ls -l "$1"', "-", f], capture_output=True, text=True).stdout
    assert gate(listed)[0] == 0, listed


def test_a_q4_refusal_refuses_and_its_pass_does_not(tmp_path, monkeypatch):
    r = run(Harness(tmp_path), [art(tmp_path, "uncited.md", UNCITED)])
    q4 = r["results"]["q4"]
    assert (q4["state"], r["rc"]) == ("FAIL", 3)
    assert q4["findings"] and "missing-citation" in q4["findings"][0]
    # Control: the real sampler's PASS document, produced in-process with a
    # manifest that holds the cited source (its CLI prints this same dict).
    import q4_provenance_sample as q4m
    cited = art(tmp_path, "cited.md", "Acme Corporation reported revenue of 4.2 billion "
                "in 2024,\nper https://example.invalid/actually-fetched.\n")
    monkeypatch.setattr(q4m, "retrieved_predicate", lambda sid: (lambda k, v: "actually-fetched" in str(v)))
    doc = q4m.run("g-1-1", [cited], n=5, session_id="x")
    assert doc["verdict"] == "pass"
    h = Harness(tmp_path, overrides={"q4-provenance-sample.sh": (0, json.dumps(doc), "")})
    r = run(h, [cited])
    assert (r["results"]["q4"]["state"], r["rc"]) == ("PASS", 0)


def test_a_q4_refusal_gives_each_finding_kind_its_own_remedy(tmp_path):
    """. One shared remedy line came before repeat Q4 FAILs: 3 of the 6
    reruns beyond the skill's single rerun, over 28 worker closes. The two
    citation kinds are fixed in opposite ways (guard-6180), only a whole-file
    Read clears a decorative one, and a curl fetch is recorded since
    g-115-9263, so the old "cat or curl is invisible" was half false."""
    r = run(Harness(tmp_path), [art(tmp_path, "uncited.md", UNCITED)])
    remedy = r["results"]["q4"]["remedy"]
    assert "missing-citation:" in remedy and "decorative-citation:" in remedy, remedy
    assert "with no offset or limit" in remedy, remedy
    assert "cat or curl is invisible" not in remedy, remedy


def test_a_q4_refusal_says_a_read_from_before_a_compaction_does_not_count(tmp_path):
    """. A compaction empties the manifest Q4 reads, so a citation of a file
    read BEFORE it fails as decorative until the file is Read whole again. Nine reports
    from five agents met this and the closer reads the refusal at the moment of action,
    so the remedy is in that line and not only in a store entry (sig-55). The decorative sentence must
    still end where the over-cap route begins (guard-7786): tag, reword or drop."""
    r = run(Harness(tmp_path), [art(tmp_path, "uncited.md", UNCITED)])
    remedy = r["results"]["q4"]["remedy"]
    assert "nor does a read from before a compaction" in remedy, remedy
    assert "Read it again." in remedy, remedy
    assert remedy.index("Read it again.") < remedy.index("For a file too big to Read whole"), remedy


# ─── the session-scratch advisory reaches the closer () ────────────

def test_each_session_scratch_citation_is_a_warning_and_a_cited_note_adds_none(tmp_path):
    """The gate's advisory () prints on stderr, which the pre-flight reads
    only for unreadable output, so the closer never saw it while the note could
    still change. Now each citation in the gate's JSON line is one warning naming
    the paragraph, the path and what is missing, and the verdict is unchanged: the
    advisory never refuses. The control, on the same harness, is a note with the
    lines quoted beside the path and the host named, and it adds no warning
    (guard-4166)."""
    bare = f"{GOOD_NOTE}\n\nThe run is kept at {SCRATCH}.\n\nThe probe output is {PROBE_OUT}."
    r = run(Harness(tmp_path, note=bare))
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"]) == ("PASS", 0)
    assert ce["findings"] == [
        f"warning: paragraph 2 cites session scratch no other box can open: {SCRATCH} "
        "(no lines inline beside it; the note names no host)",
        f"warning: paragraph 3 cites session scratch no other box can open: {PROBE_OUT} "
        "(no lines inline beside it; the note names no host)",
        "warning: keep each path above as a pointer; beside it, quote in backticks the lines the "
        f"claim rests on, and name the box as \"hostname {socket.gethostname()}\" (g-375-52, guard-7485)"]
    cited = (f"{GOOD_NOTE}\n\nMeasured on hostname box-7: `VERDICT: CLEAN  TOTAL: 42 passed` "
             f"by the suite run kept at {SCRATCH}.")
    r = run(Harness(tmp_path, note=cited))
    assert (r["results"]["closure-evidence"]["state"], r["rc"]) == ("PASS", 0)
    assert r["results"]["closure-evidence"]["findings"] == []


def test_a_skipped_table_check_keeps_its_warnings_and_a_faulted_advisory_is_one(
        tmp_path, monkeypatch, capsys):
    """The advisory reads the note whatever the table check decided, so a goal with
    nothing to evidence still shows its warnings, and still reads SKIPPED, never
    PASS. A faulted advisory is a warning too, so a check that did not run never
    reads as a clean note (guard-2421). The faulted line comes from the real gate,
    run in-process with its predicate made to raise as the gate's own test does,
    so renaming the field on either side turns this red."""
    h = Harness(tmp_path)
    h.goal_json.write_text(json.dumps({"id": "g-1-1", "outcome_note": f"Kept at {SCRATCH} for review."}),
                           encoding="utf-8")
    r = run(h)
    ce = r["results"]["closure-evidence"]
    assert ce["state"] == "SKIPPED"
    assert ce["findings"][0] == (f"warning: paragraph 1 cites session scratch no other box can open: "
                                 f"{SCRATCH} (no lines inline beside it; the note names no host)")
    spec = importlib.util.spec_from_file_location("closure_evidence_gate_cli",
                                                  CORE_SCRIPTS / "closure-evidence-gate.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(cli, "scratch_citations", boom)
    monkeypatch.setattr(cli, "_gate_log", lambda *a, **k: None)  # no gate-firing row is written
    faulted = tmp_path / "faulted.json"
    faulted.write_text(json.dumps({**GOAL, "outcome_note": f"{GOOD_NOTE}\n\nKept at {SCRATCH}."}),
                       encoding="utf-8")
    assert cli.main(["--goal", "g-1-1", "--goal-json", str(faulted)]) == 0
    line = capsys.readouterr().out.strip().splitlines()[-1]
    r = run(Harness(tmp_path, overrides={"closure-evidence-gate.py": (0, line, "")}))
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], ce["findings"]) == ("PASS", [
        "warning: the session-scratch advisory did not run (boom), so its silence says nothing "
        "about the note"])


def test_advisory_entries_this_cannot_read_are_one_warning_never_a_crash(tmp_path):
    """Every other gate output this cannot read becomes a verdict, never a crash,
    because a crash costs every other check's verdict (guard-2298). Advisory entries
    of a shape it cannot read are one warning, and the table's verdict stands. The
    real gate never writes these shapes, so the lines are canned; the well-formed
    control is the first test in this section."""
    for bad in (["x"], [{"paragraph": 1, "paths": [None], "missing": ["excerpt"]}], {"paragraph": 1}):
        line = {"gate": "closure-evidence-gate", "decision": "pass", "goal_id": "g-1-1",
                "note_source": "the record's outcome_note", "problems": [], "warnings": [],
                "reason": None, "scratch_citations": bad}
        r = run(Harness(tmp_path, overrides={"closure-evidence-gate.py": (0, json.dumps(line), "")}))
        ce = r["results"]["closure-evidence"]
        assert (ce["state"], r["rc"], len(ce["findings"])) == ("PASS", 0, 1), bad
        assert ce["findings"][0].startswith(
            "warning: the session-scratch advisory's entries could not be read ("), bad


def test_a_refused_close_prints_the_gate_fix_commands_as_given(tmp_path):
    """. The real gate's fix commands ride its JSON line and close the
    FAIL remedy unindented, since a here-document's closing word must be at
    column 0. A remedy of a shape this cannot read costs only the commands."""
    r = run(Harness(tmp_path, note="OUTCOME 1: NOT MET — the widget does not build."))
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"]) == ("FAIL", 3)
    fix = ce["remedy"].split("\n")
    assert fix[0].startswith("write or correct the evidence table in the outcome note")
    assert "bash core/scripts/aspirations-add-goal.sh --source world asp-1 <<'GOAL'" in fix
    assert ("OUTCOME 1 (corrected): NOT MET - <what is missing>; deferred to <live goal-id>"
            in fix)
    assert "\nGOAL\n" in vp.render(r) and "\nROWS\n" in vp.render(r)
    line = {"gate": "closure-evidence-gate", "decision": "block", "goal_id": "g-1-1",
            "note_source": "the record's outcome_note", "problems": ["x"], "warnings": [],
            "reason": None, "remedy": "not-a-list"}
    r = run(Harness(tmp_path, overrides={"closure-evidence-gate.py": (3, json.dumps(line), "")}))
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], ce["findings"]) == ("FAIL", ["x"])
    assert "\n" not in ce["remedy"] and ce["remedy"].startswith("write or correct")


# ─── the close's next step: the fix names the note the gate read; a PASS names the close ──
# (Trialled 2026-11-26 behind a session-dir marker on four worker Bodies; the marker was retired 2026-11-28, so
# there is no off state left to control for. Each test keeps the control that still has a meaning.)


@pytest.fixture(autouse=True)
def _no_worker_role_from_the_box(monkeypatch):
    """A worker Body runs this suite with BODY_ROLE=worker set, and a worker run that names no --summary-file stops
    before any check. Every test in this file starts with the role unset; the worker-stop test sets it itself."""
    monkeypatch.delenv("BODY_ROLE", raising=False)


@pytest.fixture(autouse=True)
def _no_product_clones_from_the_box(monkeypatch):
    """The cited-commits check reads the product checkouts named by AGENT_WRITE_PATH, else by the bound agent's
    local-paths.conf, which on a fleet box is every product clone. Every test here starts with none; a test that
    wants clones passes cited_roots."""
    monkeypatch.setenv("AGENT_WRITE_PATH", "")


def test_a_run_that_checked_no_note_says_pass_the_file_not_write_the_outcome_note(tmp_path):
    """A worker keeps its narrative in a file (worker-loop Phase 3.9), so a run with no --summary-file over an
    empty record checks nothing. The fix says so and names the flag; a refused note ON the record keeps the line that
    says to correct the outcome note."""
    ce = run(Harness(tmp_path, note=""))["results"]["closure-evidence"]
    assert ce["state"] == "FAIL" and ce["summary"].startswith("refused. Note checked: nothing")
    first = ce["remedy"].split("\n")[0]
    assert first.startswith("no note was checked: the record has no outcome_note and this run passed no "
                            "--summary-file."), first
    assert "re-run this with --summary-file <that file>" in first and "as --narrative-file" in first
    assert "outcome note:" not in first
    ce = run(Harness(tmp_path, note=BAD_NOTE))["results"]["closure-evidence"]
    assert ce["state"] == "FAIL" and ce["remedy"].split("\n")[0] == (
        "write or correct the evidence table in the outcome note: " + vp.TABLE_ROWS)


def test_a_run_that_checked_the_summary_file_names_that_file(tmp_path):
    """The gate read the file this run passed, so the fix is in that file, not on the record."""
    bad = art(tmp_path, "narrative.md", BAD_NOTE + "\n")
    ce = run(Harness(tmp_path, note=""), summary_file=bad)["results"]["closure-evidence"]
    assert ce["state"] == "FAIL" and "the close's --summary text" in ce["summary"], ce["summary"]
    assert ce["remedy"].split("\n")[0] == (f"correct the rows in {bad}: " + vp.TABLE_ROWS
                                           + ". Then re-run this with the same --summary-file.")


def test_a_run_that_named_a_missing_summary_file_fails_and_says_to_write_it(tmp_path):
    """: this read as ERROR, "a check could not run". It refuses, and there are no rows to correct."""
    gone = str(tmp_path / "narrative.md")
    r = run(Harness(tmp_path, note=""), summary_file=gone)
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"]) == ("FAIL", 3), ce
    assert ce["remedy"].startswith(f"write {gone} first"), ce["remedy"]


def test_a_pass_prints_the_close_command_and_a_fail_does_not(tmp_path):
    """After a PASS the closer still judges Q1.5-Q3, then closes, so a PASS prints that close filled in for this goal,
    naming the file this run checked. A FAIL prints no close."""
    good = art(tmp_path, "narrative.md", GOOD_NOTE + "\n")
    r = run(Harness(tmp_path, note=""), summary_file=good)
    assert (r["verdict"], r["results"]["closure-evidence"]["state"]) == ("PASS", "PASS")
    assert vp.render(r).splitlines()[-1] == (
        "  next, after that judgement: bash core/scripts/iteration-close.sh --phase verify --goal g-1-1 "
        "--status <completed|blocked|skipped> --source world --outcome <deep|routine> "
        f"--summary \"<one line: what this unit did>\" --narrative-file {good}")
    assert "next, after that judgement" not in vp.render(run(Harness(tmp_path, note="")))


def test_a_recurring_pass_says_the_close_routes_through_complete_by(tmp_path, monkeypatch):
    """The table check reads 'never status=completed' on a recurring goal, which is the record's status; the close
    still takes --status completed (iteration-close routes it through complete-by). The printed close says so, and only
    for a recurring goal: the one-shot control below prints no such clause."""
    monkeypatch.setenv("BODY_ROLE", "worker")  # the worker close is the iteration-close line; a reducer is pinned below
    h = Harness(tmp_path, note="")
    h.goal_json.write_text(json.dumps({**GOAL, "recurring": True, "outcome_note": ""}), encoding="utf-8")
    r = run(h)
    assert r["verdict"] == "PASS" and r["results"]["closure-evidence"]["summary"].startswith(
        "did not apply: recurring goal"), r["results"]["closure-evidence"]["summary"]
    assert vp.render(r).splitlines()[-1].endswith(
        "--narrative-file <your Phase 3.9 narrative file> (recurring goal: this close routes --status completed "
        "through complete-by, and the record stays pending)")
    one_shot = run(Harness(tmp_path, note=GOOD_NOTE))
    assert one_shot["verdict"] == "PASS" and "complete-by" not in vp.render(one_shot).splitlines()[-1]


@pytest.mark.parametrize("role", [None, "", "reducer"])
def test_a_recurring_pass_on_a_reducer_names_recurring_close_and_never_iteration_close(tmp_path, monkeypatch, role):
    """: a reducer that closes a recurring goal with iteration-close --phase verify directly is the guard-1591
    anti-pattern (substantive_runs, substantive_hits and consecutive_deep do not advance). Only BODY_ROLE=worker keeps the
    iteration-close line; a one-shot goal prints it whatever the role."""
    if role is None:
        monkeypatch.delenv("BODY_ROLE", raising=False)
    else:
        monkeypatch.setenv("BODY_ROLE", role)
    h = Harness(tmp_path, note="")
    h.goal_json.write_text(json.dumps({**GOAL, "recurring": True, "outcome_note": ""}), encoding="utf-8")
    r = run(h)
    assert r["verdict"] == "PASS" and r["results"]["closure-evidence"]["summary"].startswith("did not apply: recurring goal")
    last = vp.render(r).splitlines()[-1]
    assert last.startswith("  next, after that judgement: bash core/scripts/recurring-close.sh g-1-1 <routine|deep> --source world "), last
    assert "iteration-close.sh --phase verify --goal" not in last and "--narrative-file" not in last
    one_shot = vp.render(run(Harness(tmp_path, note=GOOD_NOTE))).splitlines()[-1]
    assert "iteration-close.sh --phase verify --goal g-1-1" in one_shot and "recurring-close" not in one_shot


class _Reached(Exception):
    """Raised by a stand-in pre-flight: the run got past the CLI's refusals to the checks."""


def _reach(*_args, **_kwargs):
    raise _Reached()


def test_a_worker_run_that_names_no_file_stops_before_any_check(monkeypatch, capsys):
    """30 of 133 runs in 53 h refused a table they never read: a worker's table is in its Phase 3.9 file. A worker
    run that would write and names no --summary-file stops at once, rc 2, naming the flag. Each control lifts ONE
    condition (a file named, --no-write, not a worker) and reaches the checks."""
    monkeypatch.setattr(vp, "preflight", _reach)
    monkeypatch.setenv("BODY_ROLE", "worker")
    assert vp.main(["--goal", "g-1-1", "--source", "world"]) == 2
    err = capsys.readouterr().err
    assert err.strip() == vp.WORKER_NEEDS_FILE and "re-run this with --summary-file <that file>" in err
    for argv, role in ((["--goal", "g-1-1", "--summary-file", "narrative.md"], "worker"),
                       (["--goal", "g-1-1", "--no-write"], "worker"),
                       (["--goal", "g-1-1"], None)):
        if role is None:
            monkeypatch.delenv("BODY_ROLE", raising=False)
        else:
            monkeypatch.setenv("BODY_ROLE", role)
        with pytest.raises(_Reached):
            vp.main(argv)


# ─── an artifact from before the claim is warned about (artifact currency) ──

PLAIN = "Plain prose with no entity facts.\n"


def test_an_artifact_that_predates_the_claim_is_warned_and_one_made_after_it_is_not(tmp_path):
    """Q1's artifact is copied onto the goal verbatim, and a log left by an earlier run
    passes the existence check. A found artifact last modified before the checkpoint's
    claim time draws a warning, and a diary line because the copy is made either way.
    Nothing else changes: the verdict, the rc and the stamped pair are what they were.
    The control, on the same harness and claim, is a file modified after the claim: no
    warning and no diary line."""
    old = stamp(art(tmp_path, "cycle203.log", PLAIN), "2026-10-04T07:41:05")
    h = Harness(tmp_path, selected_at=CLAIMED)
    r = run(h, [old])
    a = r["results"]["artifact"]
    assert (a["state"], r["rc"], a["data"]["stale"]) == ("PASS", 0, [old])
    assert len(a["findings"]) == 1 and a["findings"][0].startswith(
        f"warning: {old} predates this unit's claim (modified 2026-10-04T07:41:05, "
        f"claimed {CLAIMED}, 17 h 3 min earlier)"), a["findings"]
    assert a["summary"].endswith("; 1 predate this unit's claim")
    assert ["phase_progress.q1_passed=true", "--set", f"phase_progress.q1_artifact={old}"] in h.checkpoint_sets()
    assert f"Q1 artifact predates this unit's claim: {old}" in h.diary()
    new = stamp(art(tmp_path, "cycle220.log", PLAIN), "2026-10-05T00:50:00")
    h = Harness(tmp_path, selected_at=CLAIMED)
    r = run(h, [new])
    a = r["results"]["artifact"]
    assert (a["state"], r["rc"], a["findings"], a["data"]["stale"]) == ("PASS", 0, [], [])
    assert a["summary"] == f"1 file(s) exist: {new}"
    assert not any(d.startswith("Q1 artifact predates") for d in h.diary())


def test_currency_follows_the_modification_time_never_the_file_name_or_its_order(tmp_path):
    """The observed value was the EARLIER of two logs in one directory, and a first guess
    was that the lexicographically first name wins. Both assignments of the older mtime
    (to the lower name, then to the higher) are run with the files passed in both orders:
    it is always the older file, and only it, that draws the warning."""
    lo, hi = str(tmp_path / "cycle203.log"), str(tmp_path / "cycle220.log")
    for older, newer in ((lo, hi), (hi, lo)):
        stamp(art(tmp_path, Path(older).name, PLAIN), "2026-10-04T07:41:05")
        stamp(art(tmp_path, Path(newer).name, PLAIN), "2026-10-05T00:50:00")
        for passed in ([lo, hi], [hi, lo]):
            a = run(Harness(tmp_path, selected_at=CLAIMED), passed)["results"]["artifact"]
            assert a["data"]["stale"] == [older], (older, passed)
            assert len(a["findings"]) == 1 and a["findings"][0].startswith(
                f"warning: {older} predates this unit's claim"), (older, passed)


def test_a_file_modified_at_the_claim_is_current_and_one_second_before_it_is_not(tmp_path):
    """The boundary: an artifact is current from the second of the claim on."""
    at = stamp(art(tmp_path, "at.log", PLAIN), CLAIMED)
    before = stamp(art(tmp_path, "before.log", PLAIN), "2026-10-05T00:44:07")
    a = run(Harness(tmp_path, selected_at=CLAIMED), [at])["results"]["artifact"]
    assert (a["findings"], a["data"]["stale"]) == ([], [])
    a = run(Harness(tmp_path, selected_at=CLAIMED), [before])["results"]["artifact"]
    assert a["data"]["stale"] == [before]
    assert "0 h 0 min earlier" in a["findings"][0]


@pytest.mark.parametrize("anchor,selected_at,why", [
    ("g-1-1", None, "the checkpoint's selected_at None is not a time"),
    ("g-1-1", "yesterday", "the checkpoint's selected_at 'yesterday' is not a time"),
    ("g-9-9", CLAIMED, "the checkpoint anchors g-9-9, not g-1-1"),
    (None, CLAIMED, "no checkpoint anchors this goal"),
])
def test_a_claim_time_that_cannot_be_read_for_this_goal_is_said_and_never_read_as_current(
        tmp_path, anchor, selected_at, why):
    """The file is dated 2020, so a claim time would flag it. With none readable for THIS
    goal the check says it did not run: it neither flags the file nor calls it current,
    and it never refuses. Each case is paired with the readable-claim control in the
    first test of this section."""
    old = stamp(art(tmp_path, "cycle203.log", PLAIN), "2020-01-01T00:00:00")
    h = Harness(tmp_path, anchor=anchor, selected_at=selected_at)
    r = run(h, [old])
    a = r["results"]["artifact"]
    assert (a["state"], r["rc"], a["data"]["stale"]) == ("PASS", 0, [])
    assert a["findings"] == [f"warning: currency not checked ({why}), so a file left by an "
                             "earlier run would read the same as this unit's"]
    assert not any(d.startswith("Q1 artifact predates") for d in h.diary())


@pytest.mark.parametrize("raw,expected", [
    ("2026-10-05T00:44:08", datetime(2026, 10, 5, 0, 44, 8)),
    ("2026-10-05T00:44:08Z", datetime(2026, 10, 5, 0, 44, 8)),
    ("2026-10-05T02:44:08+02:00", datetime(2026, 10, 5, 0, 44, 8)),
    ("2026-10-05T00:44:08.250000", datetime(2026, 10, 5, 0, 44, 8, 250000)),
])
def test_the_claim_time_is_read_as_naive_utc(raw, expected):
    assert vp.claim_time({"goal_id": "g-1-1", "selected_at": raw}, "g-1-1") == (expected, "")


def test_a_no_write_run_still_checks_currency_and_writes_nothing(tmp_path):
    """--no-write is for a reader or a goal you are not closing; it still reads the
    checkpoint, so one hand-picked artifact can be checked before it is stamped."""
    old = stamp(art(tmp_path, "cycle203.log", PLAIN), "2026-10-04T07:41:05")
    h = Harness(tmp_path, selected_at=CLAIMED)
    r = run(h, [old], write=False)
    assert r["results"]["artifact"]["data"]["stale"] == [old]
    assert [h.writes(n) for n in ("loop-state-save.sh", "execution-diary.sh", "wm-append.sh")] == [[], [], []]


def test_an_mtime_this_cannot_convert_is_one_warning_never_a_crash(tmp_path, monkeypatch):
    """A crash here would cost every other check's verdict (guard-2298). The file reports a
    modification time past the year 9999, which no datetime holds. It is planted through
    stat and not os.utime, because a filesystem may clamp a far-future utime to a time it
    can hold (ext4 stops at 2446) and then nothing fails there: this test was green on
    tmpfs and red on ext4 until then. The control, on the same harness, is a file with an
    ordinary mtime and no such warning."""
    odd = art(tmp_path, "odd.log", PLAIN)
    real_stat = Path.stat

    def stat(self, *a, **k):
        st = real_stat(self, *a, **k)
        if str(self) != odd:
            return st
        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid,
                               st.st_size, int(st.st_atime), 2 ** 40, int(st.st_ctime)))
    monkeypatch.setattr(Path, "stat", stat)
    r = run(Harness(tmp_path, selected_at=CLAIMED), [odd])
    a = r["results"]["artifact"]
    assert (a["state"], r["rc"]) == ("PASS", 0)
    assert len(a["findings"]) == 1 and a["findings"][0].startswith(
        f"warning: currency not checked for {odd} ("), a["findings"]
    ok = stamp(art(tmp_path, "ok.log", PLAIN), "2026-10-05T00:50:00")
    assert run(Harness(tmp_path, selected_at=CLAIMED), [ok])["results"]["artifact"]["findings"] == []


# ─── not-applied and could-not-run are never a pass ─────────────────────────

def test_a_skipped_q4_is_not_a_pass_and_is_recorded_as_skipped(tmp_path):
    h = Harness(tmp_path)
    r = run(h, [art(tmp_path, "cited.md", CITED_UNRESOLVABLE)])
    assert r["results"]["q4"]["state"] == "SKIPPED"
    assert "NOT a pass" in r["results"]["q4"]["summary"]
    assert ["phase_progress.q4_passed=false", "--set", "phase_progress.q4_verdict=skipped"] in h.checkpoint_sets()


def test_a_crashed_gate_is_an_error_never_a_pass_or_a_refusal(tmp_path):
    crash = (1, "", "Traceback (most recent call last):\nImportError: boom")
    h = Harness(tmp_path, overrides={"closure-evidence-gate.py": crash})
    r = run(h)
    assert (r["results"]["closure-evidence"]["state"], r["verdict"], r["rc"]) == ("ERROR", "ERROR", 4)
    assert r["results"]["q1"]["state"] == "OPEN"  # judged by the closer, not passed
    assert not any("q1_passed" in " ".join(s) for s in h.checkpoint_sets())


def test_verdict_read_from_output_not_exit_code(tmp_path):
    # rc 0 with a "fail" verdict is a disagreement: ERROR, not a pass.
    doc = {"verdict": "fail", "sampled_count": 1, "clusters_total": 1, "findings": []}
    h = Harness(tmp_path, overrides={"q4-provenance-sample.sh": (0, json.dumps(doc), "")})
    r = run(h, [art(tmp_path, "a.md", UNCITED)])
    assert r["results"]["q4"]["state"] == "ERROR"


# ─── the replaced steps' state writes are still made (guard-1867) ───────────

def test_a_clean_close_makes_the_same_writes_the_skill_steps_made(tmp_path, monkeypatch):
    import q4_provenance_sample as q4m
    a = art(tmp_path, "cited.md", "Acme Corporation reported revenue of 4.2 billion in 2024,\n"
            "per https://example.invalid/actually-fetched.\n")
    monkeypatch.setattr(q4m, "retrieved_predicate", lambda sid: (lambda k, v: "actually-fetched" in str(v)))
    doc = q4m.run("g-1-1", [a], n=5, session_id="x")
    h = Harness(tmp_path, checks=[PASSING], overrides={"q4-provenance-sample.sh": (0, json.dumps(doc), "")})
    r = run(h, [a])
    assert r["rc"] == 0 and r["write_failures"] == [] and r["not_written"] == []
    assert h.checkpoint_sets() == [
        ["phase_progress.standard_checks_passed=1/1"],
        ["phase_progress.q1_passed=true", "--set", f"phase_progress.q1_artifact={a}"],
        ["phase_progress.q4_passed=true", "--set", "phase_progress.q4_verdict=pass"]]
    assert h.diary() == ["Verify: 1/1 standard checks passed", f"Q1 passed: artifact={a}",
                         "Q4 provenance: pass, 1/1 cluster(s)"]
    assert h.gaps() == []


def test_failures_write_verification_gaps_and_no_q1_pass(tmp_path):
    h = Harness(tmp_path)
    r = run(h, [art(tmp_path, "uncited.md", UNCITED)], claim="notes.md contains the plan")
    assert r["rc"] == 3
    gaps = h.gaps()
    assert [g["observation"].split(" FAIL")[0] for g in gaps] == [
        "verify pre-flight positive-state", "verify pre-flight q4"]
    assert all(g["type"] == "verification_gap" and g["source_goal"] == "g-1-1" for g in gaps)
    assert not any("q1_passed" in " ".join(s) for s in h.checkpoint_sets())
    assert ["phase_progress.q4_passed=false", "--set", "phase_progress.q4_verdict=fail"] in h.checkpoint_sets()


def test_no_checkpoint_key_lands_on_a_checkpoint_anchoring_another_goal(tmp_path):
    h = Harness(tmp_path, anchor="g-9-9")
    r = run(h)
    assert r["results"]["q1"]["state"] == "PASS"
    assert h.checkpoint_sets() == []
    assert any("anchors g-9-9" in x for x in r["not_written"])
    assert h.diary() == ["Q1 passed: artifact=closure-evidence table"]
    # Control: an ABSENT checkpoint still gets the update, whose missing-checkpoint
    # warning and ledger row are how a skipped anchor is detected.
    h = Harness(tmp_path, anchor=None)
    r = run(h)
    assert h.checkpoint_sets() == [["phase_progress.q1_passed=true", "--set",
                                    "phase_progress.q1_artifact=closure-evidence table"]]
    # That update exits 0 and keeps nothing, so it is never listed as written.
    assert not any(x.startswith("checkpoint") for x in r["wrote"])
    assert r["not_written"] == ["checkpoint q1_passed=true q1_artifact=closure-evidence table: "
                                "no iteration checkpoint exists, so the update kept nothing"]


def test_no_write_makes_no_write_at_all(tmp_path):
    h = Harness(tmp_path, checks=[GENUINE_FAIL])
    r = run(h, [art(tmp_path, "uncited.md", UNCITED)], claim="notes.md contains the plan", write=False)
    assert r["rc"] == 3
    # The checkpoint is READ, since its claim time feeds the artifact's currency; a read is no write.
    assert [h.writes(n) for n in ("loop-state-save.sh", "execution-diary.sh", "wm-append.sh")] == [[], [], []]


# ─── the carrier side of the close: deferred outcomes () ─────────

def _entry(n=1, **kw):
    return {"from_goal": f"g-377-{n:02d}", "outcome_index": n, "text": f"outcome {n} of the pilot run",
            "deferred_at": "2026-11-24T10:00:00", "deferred_by": "alpha", **kw}


ANSWERED = {"disposition": "met", "evidence": "measured 14 of 14. Source: the run log",
            "addressed_at": "2026-11-24T11:00:00", "addressed_by": "alpha"}


def _line(h):
    return vp.check_deferred_outcomes("g-1-1", "world", h)


def test_an_unaddressed_entry_refuses_and_the_same_entry_answered_passes(tmp_path):
    refused = run(Harness(tmp_path, deferred=[_entry()]))
    d = refused["results"]["deferred-outcomes"]
    assert (d["state"], refused["rc"]) == ("FAIL", 3), d
    assert d["findings"] == ['entry 1: from g-377-01 outcome 1: no disposition yet. "outcome 1 of the pilot run"']
    assert "aspirations-update-goal.sh --source world g-1-1 deferred_outcomes" in d["remedy"]
    assert d["remedy"].count("\n") >= 5, "the remedy keeps one command per line"
    # The control (guard-1082): the SAME fixture with that entry answered.
    passed = run(Harness(tmp_path, deferred=[_entry(**ANSWERED)]))
    d = passed["results"]["deferred-outcomes"]
    assert (d["state"], passed["rc"]) == ("PASS", 0), d
    assert d["data"] == {"entries": 1, "unaddressed": 0}


@pytest.mark.parametrize("deferred", [None, []])
def test_a_goal_that_holds_no_entries_reads_skipped_and_never_pass(tmp_path, deferred):
    d = _line(Harness(tmp_path, deferred=deferred))
    assert d["state"] == "SKIPPED" and "not evidence" in d["summary"]


def test_a_recurring_goal_is_skipped_as_its_own_close_skips_it(tmp_path):
    h = Harness(tmp_path, deferred=[_entry()])
    h.record["recurring"] = True
    assert _line(h)["state"] == "SKIPPED"


def test_every_unaddressed_entry_is_named_and_an_answered_one_is_not(tmp_path):
    d = _line(Harness(tmp_path, deferred=[_entry(1), _entry(2, **ANSWERED), _entry(3, disposition="met")]))
    assert d["state"] == "FAIL" and "2 of 3 entries" in d["summary"]
    assert [f.split(":")[0] for f in d["findings"]] == ["entry 1", "entry 3"]
    assert "met needs evidence" in d["findings"][1]


def test_a_field_that_is_not_a_list_refuses_with_the_gates_own_problem(tmp_path):
    d = _line(Harness(tmp_path, deferred="see the progress note"))
    assert d["state"] == "FAIL" and "not a list" in d["summary"] and d["findings"] == [d["summary"][len("refused: "):]]


@pytest.mark.parametrize("entries", [
    [_entry()],                                                          # no disposition
    [_entry(**ANSWERED)],                                                # met with its evidence
    [_entry(disposition="met")],                                         # met, no evidence
    [_entry(disposition="not-met", evidence="never measured")],          # not-met with its evidence
    [_entry(disposition="not-met")],                                     # not-met, no evidence
    [_entry(disposition="re-deferred", re_deferred_to="g-9-9")],         # re-deferred to a goal
    [_entry(disposition="re-deferred")],                                 # re-deferred to nothing
    [_entry(disposition="re-deferred", re_deferred_to="g-1-1")],         # re-deferred to itself
    [_entry(**ANSWERED), _entry(2)],                                     # one of two answered
    "not a list",
])
def test_the_line_agrees_with_the_completion_gate_on_every_shape(tmp_path, entries):
    h = Harness(tmp_path, deferred=entries)
    d = _line(h)
    assert (d["state"] == "FAIL") == gate_evaluate(h.record)["would_block"], d
    assert d["state"] in ("FAIL", "PASS")


def test_the_line_is_the_gates_own_verdict_and_not_a_copy_of_its_rules(tmp_path, monkeypatch):
    """The record holds no entries at all, so only a line built on evaluate can say 2 of 2 here."""
    fake = {"would_block": True, "decision_path": "unaddressed", "entry_count": 2,
            "unaddressed": [{"entry": 2, "reason": "stub reason", "from_goal": "g-8-8", "outcome_index": 3,
                             "text": "stub text"}]}
    monkeypatch.setattr(vp, "deferred_outcomes_evaluate", lambda goal: fake)
    d = _line(Harness(tmp_path))
    assert d["state"] == "FAIL" and "1 of 2 entries" in d["summary"]
    assert d["findings"] == ['entry 2: from g-8-8 outcome 3: stub reason. "stub text"']


def test_the_line_reads_the_record_and_never_runs_the_status_write(tmp_path):
    h = Harness(tmp_path, deferred=[_entry()])
    run(h)
    called = [(n, a[2:]) for n, a, _ in h.calls]
    assert ("aspirations-query.sh", ["--goal-field", "id", "g-1-1", "--full"]) in called
    assert {n for n, _ in called} <= {"verify-check-eval.sh", "closure-evidence-gate.py", "aspirations-query.sh",
                                      "loop-state-save.sh", "execution-diary.sh", "wm-append.sh"}
    assert not any("status" in a and "completed" in a for _, a in called)
    # And a --no-write run, which is the reader's: the FAIL still reads and nothing at all is written.
    h = Harness(tmp_path, deferred=[_entry()])
    assert run(h, write=False)["results"]["deferred-outcomes"]["state"] == "FAIL"
    assert [h.writes(n) for n in ("loop-state-save.sh", "execution-diary.sh", "wm-append.sh")] == [[], [], []]


def test_a_projected_record_is_an_error_and_the_full_one_is_not(tmp_path):
    projected = {"asp_id": "asp-1", "category": "c", "goal_id": "g-1-1", "source": "world",
                 "status": "in-progress", "title": "t"}
    h = Harness(tmp_path, overrides={"aspirations-query.sh": (0, json.dumps([projected]), "")})
    d = _line(h)
    assert d["state"] == "ERROR" and "projected" in d["summary"]
    full = {**projected, "verification": {"outcomes": ["x"]}}  # the control: the same row with a canary
    h = Harness(tmp_path, overrides={"aspirations-query.sh": (0, json.dumps([full]), "")})
    assert _line(h)["state"] == "SKIPPED"


def test_a_superseded_rehome_stub_beside_the_live_record_is_ignored(tmp_path):
    h = Harness(tmp_path, deferred=[_entry()])
    stub = {"id": "g-1-1", "status": "superseded", "rehomed_to": "asp-2", "verification": {"outcomes": ["x"]}}
    h.overrides["aspirations-query.sh"] = (0, json.dumps([stub, h.record]), "")
    assert _line(h)["state"] == "FAIL"
    h.overrides["aspirations-query.sh"] = (0, json.dumps([h.record, dict(h.record)]), "")  # two live copies
    assert _line(h)["state"] == "ERROR"


@pytest.mark.parametrize("reply", [(1, "", "boom"), (0, "", ""), (0, "not json", ""), (0, "[]", ""), (0, "{}", "")])
def test_a_query_that_gives_no_record_is_an_error_and_never_a_skip(tmp_path, reply):
    d = _line(Harness(tmp_path, overrides={"aspirations-query.sh": reply}))
    assert d["state"] == "ERROR", d


def test_a_query_failure_makes_the_preflight_incomplete_and_not_passed(tmp_path):
    r = run(Harness(tmp_path, overrides={"aspirations-query.sh": (1, "", "boom")}))
    assert (r["results"]["deferred-outcomes"]["state"], r["verdict"], r["rc"]) == ("ERROR", "ERROR", 4)


def test_the_rendered_line_names_each_entry_and_its_remedy(tmp_path):
    out = vp.render(run(Harness(tmp_path, deferred=[_entry(1), _entry(2)])))
    assert "deferred-outcomes FAIL" in out and "2 of 2 entries unaddressed" in out
    assert out.count("no disposition yet") == 2
    assert "fix: Address every entry on THIS goal's record" in out


def test_the_projection_canaries_match_the_ones_the_append_script_trusts():
    spec = importlib.util.spec_from_file_location("goal_field_append", CORE_SCRIPTS / "goal-field-append.py")
    gfa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gfa)
    assert vp.FULL_RECORD_CANARIES == gfa.UNPROJECTED_CANARIES


# ─── a skipped close owes no evidence table () ────────────────────────────────────────

# A moot goal's note: its one outcome is NOT MET and defers to nothing, because nothing is left to do.
MOOT_NOTE = "OUTCOME 1: NOT MET — the premise no longer holds, so there is nothing left to build."
OPEN_NOTE = "OUTCOME 1: NOT MET — the premise no longer holds. The goal g-1-1 itself remains open."


def test_the_note_that_fails_a_completed_close_does_not_fail_a_skipped_one(tmp_path):
    """Measured on , 2026-12-11: a moot goal's note read FAIL here (rc 3, q1 not established) while the gate
    itself, asked with --status skipped, passed it. The control is the SAME note judged as a completed close: it must
    still FAIL, or the skipped result below proves nothing (guard-6688)."""
    control = run(Harness(tmp_path, note=MOOT_NOTE))
    ce = control["results"]["closure-evidence"]
    assert (ce["state"], control["rc"], control["results"]["q1"]["state"]) == ("FAIL", 3, "FAIL")
    assert any("deferred to" in f for f in ce["findings"])
    assert ce["remedy"].startswith("write or correct the evidence table in the outcome note")

    h = Harness(tmp_path, note=MOOT_NOTE)
    r = run(h, status="skipped")
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"], r["verdict"]) == ("SKIPPED", 0, "PASS")
    # The gate's own reason and the note it read; no finding, no fix.
    assert "skipped close: the open-goal check only" in ce["summary"], ce["summary"]
    assert "the record's outcome_note" in ce["summary"]
    assert ce["findings"] == [] and ce["remedy"] is None
    # SKIPPED is not evidence: Q1 stays OPEN for the closer, and no Q1 pass is written onto the goal.
    assert r["results"]["q1"]["state"] == "OPEN"
    assert h.checkpoint_sets() == [] and h.diary() == []


def test_a_skipped_close_prints_no_table_fix_and_no_not_met_release(tmp_path, monkeypatch):
    """What this printed for a moot goal was a release, which re-arms the goal at rank 1 for every Body. The gate hands
    that release to a worker Body, so the control runs as one and must print it."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    control = vp.render(run(Harness(tmp_path, note=MOOT_NOTE)))
    assert "reads NOT MET, so this pass did not finish g-1-1" in control and "--status released" in control
    assert "evidence table in the outcome note" in control
    skipped = vp.render(run(Harness(tmp_path, note=MOOT_NOTE), status="skipped"))
    for text in ("NOT MET", "--status released", "evidence table", "OUTCOME", "fix:"):
        assert text not in skipped, text
    assert "closure-evidence  SKIPPED  did not apply: skipped close: the open-goal check only" in skipped


def test_a_skipped_close_the_gate_refuses_is_a_fail_whose_fix_is_the_release_not_the_table(tmp_path):
    """The one refusal a skipped close can draw is the open-goal check (): its note says the goal itself is
    still open. The control quotes the same words, which the gate does not read, and passes."""
    r = run(Harness(tmp_path, note=OPEN_NOTE), status="skipped")
    ce = r["results"]["closure-evidence"]
    assert (ce["state"], r["rc"], r["results"]["q1"]["state"]) == ("FAIL", 3, "FAIL")
    assert any("still open" in f for f in ce["findings"]), ce["findings"]
    assert "--goal g-1-1 --status released --source world" in ce["remedy"]
    assert "OUTCOME" not in ce["remedy"] and "evidence table in the outcome note" not in ce["remedy"]
    quoted = 'OUTCOME 1: NOT MET — the premise no longer holds; the old note said "the goal g-1-1 itself remains open".'
    ok = run(Harness(tmp_path, note=quoted), status="skipped")
    assert (ok["results"]["closure-evidence"]["state"], ok["rc"]) == ("SKIPPED", 0)


def test_status_reaches_the_gate_beside_the_summary_file_and_a_completed_run_keeps_its_call_shape(tmp_path):
    """Each flag alone, then both together (guard-2584): --status skipped changes the verdict and --summary-file names
    the note that is read, and neither drops the other. A completed run sends no --status, so it makes the call the
    production-shape test below pins."""
    note_file = art(tmp_path, "narrative.md", MOOT_NOTE + "\n")
    both = Harness(tmp_path, note="")
    ce = run(both, summary_file=note_file, status="skipped")["results"]["closure-evidence"]
    assert ce["state"] == "SKIPPED" and "the close's --summary text" in ce["summary"], ce["summary"]
    argv = {n: a_[2:] for n, a_, _ in both.calls}["closure-evidence-gate.py"]
    # --reread-call rides every call, a skipped one included: the gate runs the re-read for a completed close only
    assert argv == ["--goal", "g-1-1", "--source", "world", "--reread-call", "--summary-file", note_file,
                    "--status", "skipped"]
    alone = Harness(tmp_path, note="")
    # --summary-file alone is judged as a completed close and FAILS: the same file passes only because of --status.
    assert run(alone, summary_file=note_file)["results"]["closure-evidence"]["state"] == "FAIL"
    assert "--status" not in {n: a_ for n, a_, _ in alone.calls}["closure-evidence-gate.py"]


def test_the_cli_passes_status_on_and_defaults_to_completed(monkeypatch):
    seen = {}

    def fake(*_args, **kw):
        seen.update(kw)
        return {"rc": 0}

    monkeypatch.setattr(vp, "preflight", fake)
    assert vp.main(["--goal", "g-1-1", "--no-write", "--json", "--status", "skipped"]) == 0
    assert seen["status"] == "skipped"
    assert vp.main(["--goal", "g-1-1", "--no-write", "--json", "--status", "blocked"]) == 0
    assert seen["status"] == "blocked"
    assert vp.main(["--goal", "g-1-1", "--no-write", "--json"]) == 0
    assert seen["status"] == "completed"


# ─── a close that is not completed is judged as what it is () ─────

# A blocked unit's note: no evidence table. A moot one (MOOT_NOTE) has a NOT MET row and no deferral.
BLOCKED_NOTE = "BLOCKED: the unit could not finish; the deploy it needs is held. A blocker is recorded."


class _Records:
    """Stands in for close-review-gate's record read, which the fidelity line makes in process. The description names an
    entity the note does not."""

    def __init__(self, note):
        self.note = note

    def load_goal(self, goal_id, source):
        return {**GOAL, "description": "Carry on from g-999-99.", "outcome_note": self.note}


@pytest.mark.parametrize("status,note", [("blocked", BLOCKED_NOTE), ("skipped", MOOT_NOTE)])
def test_a_close_that_is_not_completed_is_not_refused_on_the_completed_only_checks(tmp_path, monkeypatch, status,
                                                                                    note):
    """iteration-close.sh asks the closure-evidence gate for completed and skipped closes only, the daemon reads
    deferred_outcomes on a completed status only, and close-review (the fidelity line's diff) judges completed closes
    only. The control is the SAME note and goal judged as a completed close: it must still FAIL all three, or the result
    below proves nothing (guard-6688)."""
    monkeypatch.setattr(vp, "_gate", lambda: _Records(note))
    control = run(Harness(tmp_path, note=note, deferred=[_entry()]))
    checks = ("closure-evidence", "deferred-outcomes", "fidelity")
    assert [control["results"][c]["state"] for c in checks] == ["FAIL"] * 3 and control["rc"] == 3

    h = Harness(tmp_path, note=note, deferred=[_entry()])
    r = run(h, status=status)
    res = r["results"]
    assert (r["rc"], r["verdict"]) == (0, "PASS"), vp.render(r)
    assert [res[c]["state"] for c in (*checks, "cited-commits")] == ["SKIPPED"] * 4
    # A skip still asks the gate for its open-goal check; a blocked close asks it nothing.
    assert ("closure-evidence-gate.py" in [n for n, _, _ in h.calls]) == (status == "skipped")
    # SKIPPED is not evidence: Q1 stays OPEN for the closer, and nothing is written onto the goal.
    assert res["q1"]["state"] == "OPEN"
    assert h.checkpoint_sets() == [] and h.diary() == []


def test_a_blocked_close_reads_why_no_table_check_ran(tmp_path):
    """The reason is the line a closer reads; it names the close writer's own rule, and no fix is printed."""
    ce = run(Harness(tmp_path, note=BLOCKED_NOTE), status="blocked")["results"]["closure-evidence"]
    assert ce["summary"].startswith("did not apply: a blocked close runs no closure-evidence gate"), ce["summary"]
    assert ce["findings"] == [] and ce["remedy"] is None


# ─── a recurring goal's fidelity line reads its title, outcomes and checks () ───

class _GoalRecords:
    """The fidelity line's record read, for a goal whose description holds appended history blocks."""

    def __init__(self, note, recurring, outcomes=("the widget builds",)):
        self.note, self.recurring, self.outcomes = note, recurring, outcomes

    def load_goal(self, goal_id, source):
        return {**GOAL, "recurring": self.recurring, "outcome_note": self.note,
                "verification": {"outcomes": list(self.outcomes)},
                "description": "Standing job. History: g-999-91 g-999-92 g-999-93 g-999-94 guard-9991."}


def test_a_recurring_goal_is_not_failed_for_ids_in_its_appended_history(tmp_path, monkeypatch):
    """ reported 32 ids absent from a 32-id source and no override. Control first (guard-6688): the same
    description on a one-off goal must still FAIL, or the PASS below proves nothing."""
    monkeypatch.setattr(vp, "_gate", lambda: _GoalRecords(GOOD_NOTE, recurring=False))
    control = run(Harness(tmp_path, note=GOOD_NOTE))["results"]["fidelity"]
    assert control["state"] == "FAIL", control
    monkeypatch.setattr(vp, "_gate", lambda: _GoalRecords(GOOD_NOTE, recurring=True))
    fid = run(Harness(tmp_path, note=GOOD_NOTE))["results"]["fidelity"]
    assert fid["state"] == "PASS", fid
    assert "recurring goal: compared with its title, outcomes and checks" in fid["summary"], fid["summary"]


def test_a_recurring_goal_still_fails_for_an_outcome_entity_its_note_omits(tmp_path, monkeypatch):
    """The recurring read drops the description, not the outcomes: an id a verification outcome names is owed."""
    monkeypatch.setattr(vp, "_gate", lambda: _GoalRecords(
        GOOD_NOTE, recurring=True, outcomes=("the widget builds, as g-888-88 asked",)))
    fid = run(Harness(tmp_path, note=GOOD_NOTE))["results"]["fidelity"]
    assert fid["state"] == "FAIL" and "g-888-88" in " ".join(fid["findings"]), fid


# ─── the production call shapes, and the CLI ────────────────────────────────

def test_each_gate_is_called_the_way_the_skill_called_it(tmp_path):
    h = Harness(tmp_path)
    a = art(tmp_path, "uncited.md", UNCITED)
    run(h, [a], claim="notes.md contains the plan", evidence="x", source_file=a)
    argv = {n: a_[2:] for n, a_, _ in h.calls}
    assert argv["verify-check-eval.sh"] == ["--goal", "g-1-1", "--all"]
    # --reread-call: the pre-flight is where the re-read calls its model ()
    assert argv["closure-evidence-gate.py"] == ["--goal", "g-1-1", "--source", "world", "--reread-call"]
    assert argv["positive-state-gate.py"] == ["--claim", "notes.md contains the plan", "--evidence", "x"]
    assert argv["q4-provenance-sample.sh"] == ["--goal", "g-1-1", "--artifact", a, "--json",
                                              "--source-file", a]
    assert argv["aspirations-query.sh"] == ["--goal-field", "id", "g-1-1", "--full"]


def test_a_fold_is_graded_on_what_it_wrote_once_the_baseline_reaches_the_sampler(tmp_path):
    """, guard-2285: the sampler's --authored-against was accepted by its CLI
    and passed by no caller, so a fold's carried text still FAILED Q4 on the one path a
    folder closes by. Control first (guard-2421): the same fold unscoped must FAIL, or
    the scoped result below proves nothing."""
    authored = ("Acme Corporation reported revenue of 4.2 billion in 2024,\n"
                "per https://example.invalid/actually-fetched.\n")
    fold = art(tmp_path, "fold.md", UNCITED + "\n\n\n" + authored)
    base = art(tmp_path, "baseline.md", UNCITED)
    control = run(Harness(tmp_path), [fold])["results"]["q4"]
    assert control["state"] == "FAIL"
    assert "--authored-against" in control["remedy"], "the refusal must name the way out"
    h = Harness(tmp_path)
    q4 = run(h, [fold], authored_against=base)["results"]["q4"]
    assert q4["state"] != "FAIL", q4
    argv = {n: a_[2:] for n, a_, _ in h.calls}
    assert argv["q4-provenance-sample.sh"][-2:] == ["--authored-against", base]


def test_a_baseline_with_two_artifacts_is_an_error_and_not_a_whole_file_grade(tmp_path):
    """The sampler's refusal (rc 2) must surface as ERROR, the one state that is not a pass."""
    a, b = art(tmp_path, "a.md", UNCITED), art(tmp_path, "b.md", UNCITED)
    r = run(Harness(tmp_path), [a, b], authored_against=art(tmp_path, "baseline.md", UNCITED))
    q4 = r["results"]["q4"]
    assert (q4["state"], r["rc"]) == ("ERROR", 4), q4
    assert any("exactly one" in f for f in q4["findings"]), q4


@pytest.mark.parametrize("args", [["--source", "world"], ["--goal", "g-1-1", "--evidence", "x"],
                                  ["--goal", "g-1-1", "--status", "released"]])
def test_usage_errors_exit_2_and_never_run_a_check(args):
    p = subprocess.run([sys.executable, str(CORE_SCRIPTS / "verify-preflight.py"), *args],
                       capture_output=True, text=True, cwd=str(PROJECT_ROOT), timeout=60)
    assert p.returncode == 2 and "VERIFY PRE-FLIGHT" not in p.stdout


def test_the_verify_skill_runs_the_preflight():
    """rb-9476: a correct script no phase invokes is inert."""
    skill = (PROJECT_ROOT / ".claude" / "skills" / "aspirations-verify" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "bash core/scripts/verify-preflight.sh --goal <goal-id>" in skill


def test_the_verify_skill_names_every_status_a_closer_passes(monkeypatch):
    """The flag shipped with no text a closer reads naming it, so a moot goal's closer ran the default and was told to
    release (g-370-12396). Each status the usage block names must be one the CLI takes."""
    skill = (PROJECT_ROOT / ".claude" / "skills" / "aspirations-verify" / "SKILL.md").read_text(
        encoding="utf-8")
    usage = skill.split("### Mechanical Pre-flight", 1)[1].split("```")[1]
    assert "[--status skipped|blocked]" in usage
    monkeypatch.setattr(vp, "preflight", lambda *_a, **_k: {"rc": 0})
    for status in ("skipped", "blocked"):
        assert vp.main(["--goal", "g-1-1", "--no-write", "--json", "--status", status]) == 0


# ─── cited-commits: a product-repo commit a MET row cites, read where it should have landed () ──
# The reader itself, against real repos, is pinned in test_cited_commit_landing.py; here it is a stub, so each
# test pins what the check does with what the reader found.


def _reader(**found):
    """A stand-in for cited_commit_landing.evaluate that records the note and the clones it was handed."""
    seen = []

    def read(note, *, clones, mind_root):
        seen.append((note, clones))
        out = {"cited": 0, "mind": 0, "unplaced": [], "on_ref": [], "not_commit": [], "flagged": [], "warn": [],
               "read_at": "2026-12-20T00:00:00Z"}
        out.update({k: list(v) for k, v in found.items()})
        return out

    read.seen = seen
    return read


FLAG = {"row": 1, "sha": "1a2b3c4d", "repo": "widget", "why": "the object is in no published namespace",
        "landing_path": "push the branch that holds 1a2b3c4d to widget's origin"}
LANDED = {"row": 1, "sha": "1a2b3c4d", "repo": "widget", "refs": ["refs/remotes/_land/heads/main"]}
UNSETTLED = {"row": 1, "sha": "1a2b3c4d", "repo": "widget", "why": "the fetch of the published namespaces failed"}
UNPLACED = {"row": 1, "sha": "1a2b3c4d", "why": "no clone on this box holds it and the row names no repo beside it"}


def test_a_cited_commit_on_no_remote_ref_fails_the_preflight_and_names_its_landing_path(tmp_path):
    r = run(Harness(tmp_path), cited_evaluate=_reader(flagged=[FLAG]))
    cc = r["results"]["cited-commits"]
    assert (cc["state"], r["verdict"], r["rc"]) == ("FAIL", "FAIL", vp.RC_FAIL), cc
    assert cc["findings"] == ["OUTCOME 1: 1a2b3c4d in widget: the object is in no published namespace, as of "
                              "2026-12-20T00:00:00Z"]
    assert cc["remedy"] == FLAG["landing_path"]
    out = vp.render(r)
    assert "cited-commits     FAIL" in out and "next, after that judgement" not in out
    landed = run(Harness(tmp_path), cited_evaluate=_reader(on_ref=[LANDED]))  # the control: the same close, landed
    assert (landed["results"]["cited-commits"]["state"], landed["verdict"]) == ("PASS", "PASS")


def test_an_unsettled_read_warns_and_an_unplaced_sha_is_only_counted(tmp_path):
    """Neither fails the close: a failed fetch stays advisory, and a token no clone here holds is mostly no commit at
    all, so it is counted and not listed."""
    r = run(Harness(tmp_path), cited_evaluate=_reader(warn=[UNSETTLED], unplaced=[UNPLACED]))
    cc = r["results"]["cited-commits"]
    assert (cc["state"], r["verdict"]) == ("SKIPPED", "PASS"), cc
    assert cc["findings"] == ["warning: OUTCOME 1: 1a2b3c4d (widget): the fetch of the published namespaces failed"]
    assert (cc["data"]["warn"], cc["data"]["unplaced"]) == (1, 1) and "1 not placed" in cc["summary"]
    both = run(Harness(tmp_path), cited_evaluate=_reader(on_ref=[LANDED], warn=[UNSETTLED]))
    assert (both["results"]["cited-commits"]["state"], both["results"]["cited-commits"]["findings"]) == (
        "PASS", cc["findings"])


def test_the_check_reads_the_records_note_else_the_summary_file_and_no_clone_from_the_box(tmp_path):
    read = _reader()
    run(Harness(tmp_path), cited_evaluate=read)
    assert read.seen == [(GOOD_NOTE, {})]  # {}: the autouse pin, so no product clone of this box was read
    narrative = art(tmp_path, "narrative.md", "OUTCOME 1: MET — committed 1a2b3c4d.\n")
    run(Harness(tmp_path, note=""), summary_file=narrative, cited_evaluate=read)
    assert read.seen[-1][0] == "OUTCOME 1: MET — committed 1a2b3c4d.\n"
    none = run(Harness(tmp_path, note=""), cited_evaluate=read)["results"]["cited-commits"]
    assert none["state"] == "SKIPPED" and len(read.seen) == 2


def test_a_skipped_or_blocked_close_reads_no_commit_and_a_failed_record_read_is_an_error(tmp_path):
    read = _reader(flagged=[FLAG])
    for status in ("skipped", "blocked"):
        cited = run(Harness(tmp_path, note=MOOT_NOTE), status=status, cited_evaluate=read)["results"]["cited-commits"]
        assert cited["state"] == "SKIPPED" and f"a {status} close" in cited["summary"] and read.seen == [], cited
    broken = run(Harness(tmp_path, overrides={"aspirations-query.sh": (1, "", "boom")}), cited_evaluate=read)
    assert broken["results"]["cited-commits"]["state"] == "ERROR" and read.seen == []


def test_product_roots_is_the_semicolon_list_from_the_environment_else_the_agents_conf(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_PATH", " /a/one ;/b/two; ")
    assert vp.product_roots() == ["/a/one", "/b/two"]
    monkeypatch.delenv("AGENT_WRITE_PATH")
    (tmp_path / "local-paths.conf").write_text('AGENT_WRITE_PATH="/c/three;/d/four"\n', encoding="utf-8")
    monkeypatch.setenv("MIND_AGENT", "testagent")
    monkeypatch.setattr(vp, "agent_dir", lambda name: tmp_path)
    assert vp.product_roots() == ["/c/three", "/d/four"]


# ─── promise-ids: a promised follow-up goal or board ask, with the id that carries it () ──
# The predicate itself is pinned in test_promise_ids.py. Here the real gates.promise_ids.evaluate runs with stand-in
# lookups, so no test reads this box's goal stores or board.

POST = "msg-20260101-000000-agent-1"
UNFILED = GOOD_NOTE + " The exporter goal is not filed yet."
ASKED = GOOD_NOTE + f" The exporter goal is not filed yet; the ask is on the board ({POST})."


def _promises(goals=None, board=frozenset({POST})):
    """gates.promise_ids.evaluate with stand-in lookups: goals maps a goal id to its goal-resolve disposition (absent:
    "unknown"), board holds the post ids (None: the board was not read). It records the source labels it was handed."""
    seen = []

    def ev(sources):
        seen.append([label for label, _ in sources])
        return vp.promise_ids.evaluate(sources, resolve_goal=lambda g: (goals or {}).get(g, "unknown"),
                                       board_ids=lambda: None if board is None else set(board))

    ev.seen = seen
    return ev


def test_a_promised_goal_with_no_id_fails_the_preflight_and_the_same_promise_with_its_post_passes(tmp_path):
    r = run(Harness(tmp_path, note=UNFILED), promise_evaluate=_promises())
    pr = r["results"]["promise-ids"]
    assert (pr["state"], r["verdict"], r["rc"]) == ("FAIL", "FAIL", vp.RC_FAIL), pr
    assert pr["findings"] == ['the note, line 1: "not filed yet" cites no goal id or board post id']
    assert pr["remedy"] == vp.PROMISE_FIX and (pr["data"]["promises"], pr["data"]["unbacked"]) == (1, 1)
    out = vp.render(r)
    assert "promise-ids       FAIL" in out and "fix: file the goal and put its id" in out
    ok = run(Harness(tmp_path, note=ASKED), promise_evaluate=_promises())  # the control: the post is cited
    assert (ok["results"]["promise-ids"]["state"], ok["verdict"]) == ("PASS", "PASS"), ok["results"]
    assert ok["results"]["promise-ids"]["findings"] == []


def test_a_promise_in_a_cited_page_fails_only_when_this_unit_wrote_the_page(tmp_path):
    page = art(tmp_path, "page.md", "# Plan\n\nThe exporter goal is not filed yet.\n")
    note = GOOD_NOTE + f" Delivered {page}."
    unbacked = f'{page}, line 3: "not filed yet" cites no goal id or board post id'
    stamp(page, "2026-10-05T01:00:00")  # after CLAIMED: this unit wrote it
    seen = _promises()
    pr = run(Harness(tmp_path, note=note, selected_at=CLAIMED), promise_evaluate=seen)["results"]["promise-ids"]
    assert (pr["state"], pr["findings"], seen.seen) == ("FAIL", [unbacked], [["the note", page]]), pr
    stamp(page, "2026-10-04T00:00:00")  # before the claim: text this unit did not write
    pr = run(Harness(tmp_path, note=note, selected_at=CLAIMED), promise_evaluate=_promises())["results"]["promise-ids"]
    assert (pr["state"], pr["findings"]) == (
        "SKIPPED", [f"warning: {unbacked}, in a cited file modified before this unit's claim"]), pr
    pr = run(Harness(tmp_path, note=note), promise_evaluate=_promises())["results"]["promise-ids"]  # no claim time
    assert pr["state"] == "SKIPPED" and "as its claim time was not read" in pr["findings"][0], pr


def test_no_promise_or_no_note_is_skipped_the_summary_file_is_the_note_and_a_failed_read_is_an_error(tmp_path):
    pr = run(Harness(tmp_path), promise_evaluate=_promises())["results"]["promise-ids"]
    assert pr["state"] == "SKIPPED" and "0 promise(s) in 1 source(s) read" in pr["summary"], pr
    pr = run(Harness(tmp_path, note=""), promise_evaluate=_promises())["results"]["promise-ids"]
    assert (pr["state"], pr["summary"]) == ("SKIPPED", "no closure note to read yet (not evidence)")
    narrative = art(tmp_path, "narrative.md", UNFILED + "\n")
    pr = run(Harness(tmp_path, note=""), summary_file=narrative, promise_evaluate=_promises())["results"]["promise-ids"]
    assert pr["state"] == "FAIL", pr
    seen = _promises()
    pr = run(Harness(tmp_path, overrides={"aspirations-query.sh": (1, "", "boom")}),
             promise_evaluate=seen)["results"]["promise-ids"]
    assert pr["state"] == "ERROR" and seen.seen == [], pr


def test_an_id_the_store_lacks_or_did_not_read_is_a_warning_and_never_a_fail(tmp_path):
    r = run(Harness(tmp_path, note=ASKED), promise_evaluate=_promises(board={"msg-20260101-000000-agent-9"}))
    pr = r["results"]["promise-ids"]
    assert (pr["state"], r["verdict"], len(pr["findings"])) == ("PASS", "PASS", 2), pr
    assert all(f"cites {POST}, which is not in this world's board" in f for f in pr["findings"])
    pr = run(Harness(tmp_path, note=ASKED), promise_evaluate=_promises(board=None))["results"]["promise-ids"]
    assert pr["state"] == "PASS" and len(pr["findings"]) == 2, pr
    assert all(f.endswith(f"cites {POST}, which was not looked up") for f in pr["findings"])


def test_a_relayed_promise_is_counted_and_never_fails(tmp_path):
    note = GOOD_NOTE + " Relayed to the reducer: the exporter goal is not filed yet."
    pr = run(Harness(tmp_path, note=note), promise_evaluate=_promises())["results"]["promise-ids"]
    assert (pr["state"], pr["data"]["relayed"], pr["data"]["promises"]) == ("SKIPPED", 1, 0), pr


def test_promise_reads_answers_none_when_a_lookup_cannot_run_and_caps_the_goal_lookups(tmp_path, monkeypatch):
    class Store:
        def resolve(self, gid, world):
            if gid == "g-123-99":
                raise OSError("store unreadable")
            return {"disposition": "live"}

        def load_board_ids(self, world):
            return set()

    class BrokenBoard(Store):
        def load_board_ids(self, world):
            raise ValueError("bad row")

    monkeypatch.setattr(vp, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(vp, "_script", lambda name: Store())
    said = []
    reads = vp.promise_reads(said)
    got = [reads["resolve_goal"](f"g-123-{n}") for n in range(1, vp.PROMISE_GOAL_IDS + 2)]
    assert got == ["live"] * vp.PROMISE_GOAL_IDS + [None]
    assert said == [f"goal ids past the first {vp.PROMISE_GOAL_IDS} were not looked up"]
    said = []
    reads = vp.promise_reads(said)
    assert reads["resolve_goal"]("g-123-99") is None and said == [
        "goal-resolve did not read g-123-99 (OSError: store unreadable)"]
    assert reads["board_ids"]() is None and said[-1] == "the board read returned no post ids"
    monkeypatch.setattr(vp, "_script", lambda name: BrokenBoard())
    said = []
    assert vp.promise_reads(said)["board_ids"]() is None and said == ["the board was not read (ValueError: bad row)"]
    monkeypatch.setattr(vp, "WORLD_DIR", None)
    said = []
    reads = vp.promise_reads(said)
    assert (reads["resolve_goal"]("g-123-1"), said) == (None, ["no world is configured, so no goal id was looked up"])


def test_the_lookups_are_the_real_readers_by_name():
    """The seams the test above replaces exist under these names, so a rename fails here and not on a live close."""
    assert callable(vp._script("goal-resolve").resolve)
    assert callable(vp._script("board-citation-check").load_board_ids)


# ─── --summary: the closure note itself, as the two close scripts take it () ───

# As a Mind typed it. argparse read --summary as a shortened --summary-file, so the text was opened as a file.
TYPED = ("OUTCOME 1: MET — the archive sweep returned 0 and the stage census read 0 in all seven stages. Source: the "
         "sweep's own output, then a read-back of the census in the same session, both quoted in this unit's journal "
         "entry, with the count before the sweep (0) and after it (0) beside each other. It carries on from g-999-99.")


@pytest.mark.parametrize("status", ["completed", "skipped"])
def test_every_check_that_reads_the_note_reads_the_text_under_summary(tmp_path, monkeypatch, status):
    monkeypatch.setattr(vp, "_gate", lambda: _Records(""))      # its description names , as the text does
    h, cited, promised = Harness(tmp_path, note=""), _reader(), _promises()
    r = run(h, summary=TYPED, status=status, cited_evaluate=cited, promise_evaluate=promised)
    res = r["results"]
    ce = res["closure-evidence"]
    assert (r["rc"], ce["state"]) == (0, "PASS" if status == "completed" else "SKIPPED"), vp.render(r)
    assert "the close's --summary text" in ce["summary"], ce["summary"]
    [(argv, stdin)] = [(a, s) for n, a, s in h.calls if n == "closure-evidence-gate.py"]
    assert "--summary-stdin" in argv and "--summary-file" not in argv and stdin == TYPED
    assert promised.seen == [["the note"]]
    if status == "completed":
        assert [n for n, _ in cited.seen] == [TYPED] and res["fidelity"]["state"] == "PASS", res["fidelity"]


def test_the_records_own_note_stands_before_the_text_as_it_does_before_the_file(tmp_path):
    cited = _reader()
    r = run(Harness(tmp_path, note=GOOD_NOTE), summary=BAD_NOTE, cited_evaluate=cited)
    assert "the record's outcome_note" in r["results"]["closure-evidence"]["summary"] and cited.seen[0][0] == GOOD_NOTE


@pytest.mark.parametrize("status, note", [("completed", BAD_NOTE), ("skipped", "g-1-1 is still open.")])
def test_a_refused_text_is_corrected_under_the_same_flag(tmp_path, status, note):
    ce = run(Harness(tmp_path, note=""), summary=note, status=status)["results"]["closure-evidence"]
    assert ce["state"] == "FAIL" and "in your --summary text" in ce["remedy"], ce["remedy"]
    assert "--summary-file" not in ce["remedy"].split("\n")[0] and "outcome note" not in ce["remedy"].split("\n")[0]


def test_an_empty_text_is_no_note(tmp_path):
    r = run(Harness(tmp_path, note=""), summary="  ")
    ce = r["results"]["closure-evidence"]
    assert ce["state"] == "FAIL" and ce["summary"].startswith("refused. Note checked: nothing")
    assert ce["remedy"].startswith("no note was checked") and r["results"]["promise-ids"]["state"] == "SKIPPED"


def test_a_pass_on_the_text_prints_the_close_that_takes_the_text(tmp_path, monkeypatch):
    last = vp.render(run(Harness(tmp_path, note=""), summary=TYPED)).splitlines()[-1]
    assert last.endswith("--outcome <deep|routine> --summary \"<the text you passed here>\""), last
    monkeypatch.setattr(vp, "check_closure_evidence", lambda *_a, **_k: vp.verdict(
        "closure-evidence", vp.SKIPPED, "did not apply: recurring goal"))
    last = vp.render(run(Harness(tmp_path, note=""), summary=TYPED)).splitlines()[-1]
    assert "recurring-close.sh g-1-1" in last and '--summary "<the OUTCOME rows>"' in last, last


def test_the_cli_takes_the_note_as_a_text_or_as_a_file_and_never_as_both(tmp_path, monkeypatch, capsys):
    h = Harness(tmp_path, note="")
    monkeypatch.setattr(vp, "run_script", h)
    monkeypatch.setattr(vp, "preflight", functools.partial(vp.preflight, run=h))
    assert len(TYPED.encode()) > 255, "longer than a file name may be"
    assert vp.main(["--goal", "g-1-1", "--no-write", "--summary", TYPED]) == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    assert "closure-evidence  PASS" in out and "File name too long" not in out
    monkeypatch.setattr(vp, "preflight", _reach)
    for both in (["--summary", TYPED, "--summary-file", "n.md"], ["--summary", TYPED, "--record-q3", "unit"],
                 ["--summary", "", "--record-q3", "unit"]):
        assert vp.main(["--goal", "g-1-1", *both]) == 2, both
    assert "--summary" in capsys.readouterr().err
    monkeypatch.setenv("BODY_ROLE", "worker")       # a worker's table stands in the file its close reads
    assert vp.main(["--goal", "g-1-1", "--summary", TYPED]) == 2
    assert capsys.readouterr().err.strip() == vp.WORKER_NEEDS_FILE


# ─── record mode: the Q2 and Q3 writes, made by the script (item 409) ───────

Q2_MODE = "the count could read 0 from a silent parse failure: checked the byte count beside it"


def rec(h, q2=None, q3=None):
    return vp.record_answers("g-1-1", "world", q2, q3, run=h)


def diary_rows(h):
    return [json.loads(s) for _, s in h.writes("execution-diary.sh")]


def test_record_q2_makes_the_keys_and_the_row_the_hand_step_made_and_runs_no_check(tmp_path):
    h = Harness(tmp_path)
    r = rec(h, q2=Q2_MODE)
    assert (r["rc"], r["write_failures"], r["notes"]) == (0, [], [])
    # The hand step: ONE update with both --set pairs, then the diary row, as typed in the skill.
    assert [a[2:] for a, _ in h.writes("loop-state-save.sh")] == [
        ["update", "--set", "phase_progress.q2_passed=true", "--set", f"phase_progress.q2_failure_mode_checked={Q2_MODE}"]]
    assert diary_rows(h) == [{"entry_type": "finding", "goal_id": "g-1-1", "content": f"Q2 passed: failure-mode={Q2_MODE}"}]
    # No check ran: the only scripts called are the checkpoint read and the two writes.
    assert [(n, a[2] if n == "loop-state-save.sh" else None) for n, a, _ in h.calls] == [
        ("loop-state-save.sh", "read"), ("loop-state-save.sh", "update"), ("execution-diary.sh", None)]
    out = vp.render_record(r)
    assert out.startswith("VERIFY RECORD g-1-1 (world): 2 write(s) made") and "no verdict" in out
    assert "PASS" not in out and "VERIFY PRE-FLIGHT" not in out


def test_record_q3_makes_its_key_and_observation_row(tmp_path):
    for scope in vp.Q3_SCOPES:
        h = Harness(tmp_path)
        assert rec(h, q3=scope)["rc"] == 0
        assert h.checkpoint_sets() == [[f"phase_progress.q3_scope={scope}"]]
        assert diary_rows(h) == [{"entry_type": "observation", "goal_id": "g-1-1", "content": f"Q3 scope: {scope}"}]


def test_both_flags_write_in_the_skills_order(tmp_path):
    h = Harness(tmp_path)
    r = rec(h, q2=Q2_MODE, q3="integration")
    assert r["rc"] == 0 and len(r["wrote"]) == 4
    order = [(n, (a[a.index("--set") + 1] if "--set" in a else json.loads(s)["content"]))
             for n, a, s in h.calls if not (n == "loop-state-save.sh" and a[2] == "read")]
    assert order == [("loop-state-save.sh", "phase_progress.q2_passed=true"),
                     ("execution-diary.sh", f"Q2 passed: failure-mode={Q2_MODE}"),
                     ("loop-state-save.sh", "phase_progress.q3_scope=integration"),
                     ("execution-diary.sh", "Q3 scope: integration")]


class _FailUpdate(Harness):
    """The checkpoint reads, and its update exits nonzero, as a refused key or a failed write does."""

    def __call__(self, argv, stdin=None):
        if Path(argv[1]).name == "loop-state-save.sh" and argv[2] == "update":
            self.calls.append(("loop-state-save.sh", list(argv), stdin))
            return 1, "", "WARN[loop-state-save:update] unknown key phase_progress.q3_scope"
        return super().__call__(argv, stdin)


def test_a_failed_write_is_reported_rc_4_never_a_clean_line_and_the_next_write_still_runs(tmp_path):
    h = _FailUpdate(tmp_path)
    r = rec(h, q3="unit")
    assert r["rc"] == 4 and len(r["write_failures"]) == 1 and "rc=1" in r["write_failures"][0]
    assert "unknown key" in r["write_failures"][0]
    assert diary_rows(h) == [{"entry_type": "observation", "goal_id": "g-1-1", "content": "Q3 scope: unit"}]
    out = vp.render_record(r)
    assert out.startswith("VERIFY RECORD g-1-1 (world): WRITE FAILED: 1 of 2 write(s) not made")
    assert "  WRITE FAILED: checkpoint q3_scope=unit: rc=1" in out
    h = Harness(tmp_path, overrides={"execution-diary.sh": (2, "", "diary unwritable")})
    r = rec(h, q2=Q2_MODE)
    assert r["rc"] == 4 and r["wrote"] == [f"checkpoint q2_passed=true q2_failure_mode_checked={Q2_MODE}"]
    assert "diary unwritable" in r["write_failures"][0]
    # Control: the same call with every write succeeding is rc 0.
    assert rec(Harness(tmp_path), q2=Q2_MODE)["rc"] == 0


def test_a_checkpoint_anchoring_another_goal_is_left_alone_and_said(tmp_path):
    """That goal's verify would skip its own Q2 and Q3 on these answers, and its close would copy them as its verdict."""
    h = Harness(tmp_path, anchor="g-9-9")
    r = rec(h, q2=Q2_MODE, q3="unit")
    assert r["rc"] == 0 and h.checkpoint_sets() == [] and len(diary_rows(h)) == 2
    assert [x.rsplit(": ", 1)[1] for x in r["not_written"]] == ["the checkpoint anchors g-9-9, not g-1-1"] * 2
    out = vp.render_record(r)
    assert out.startswith("VERIFY RECORD g-1-1 (world): 2 of 4 write(s) made;")
    assert "  not written: checkpoint q3_scope=unit: the checkpoint anchors g-9-9, not g-1-1" in out


def _missing_checkpoint_warning(tmp_path, capsys):
    """What the real loop-state-save.py prints for an update against no checkpoint file: about 1,300 characters."""
    spec = importlib.util.spec_from_file_location("loop_state_save", CORE_SCRIPTS / "loop-state-save.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._warn_checkpoint_missing(tmp_path / "iteration-checkpoint.json",
                                 argparse.Namespace(set=["phase_progress.q3_scope=unit"]))
    return capsys.readouterr().err


class _NoCheckpoint(Harness):
    """No checkpoint file: the read exits 1 with null, and the update exits 0 with its warning, persisting nothing."""
    warning = ""

    def __call__(self, argv, stdin=None):
        if Path(argv[1]).name == "loop-state-save.sh" and argv[2] == "update":
            self.calls.append(("loop-state-save.sh", list(argv), stdin))
            return 0, "", self.warning
        return super().__call__(argv, stdin)


def test_a_missing_checkpoint_still_gets_the_update_and_is_never_counted_as_written(tmp_path, capsys):
    h = _NoCheckpoint(tmp_path, anchor=None)
    h.warning = _missing_checkpoint_warning(tmp_path, capsys)
    assert len(h.warning) > 900
    r = rec(h, q3="unit")
    assert r["rc"] == 0 and h.checkpoint_sets() == [["phase_progress.q3_scope=unit"]]
    assert r["not_written"] == ["checkpoint q3_scope=unit: no iteration checkpoint exists, so the update kept nothing"]
    assert [x.split()[0] for x in r["wrote"]] == ["diary"]
    note, = r["notes"]
    assert "wrote nothing" in note and "init --goal-id" in note    # what happened, and how to re-anchor
    assert vp.render_record(r).startswith("VERIFY RECORD g-1-1 (world): 1 of 2 write(s) made;")


def test_an_unreadable_checkpoint_is_said_and_the_writes_are_still_made(tmp_path):
    h = Harness(tmp_path)
    orig = h.__call__

    def runner(argv, stdin=None):
        if Path(argv[1]).name == "loop-state-save.sh" and argv[2] == "read":
            return 0, "{not json", ""
        return orig(argv, stdin)

    r = vp.record_answers("g-1-1", "world", None, "unit", run=runner)
    assert r["rc"] == 0 and h.checkpoint_sets() == [["phase_progress.q3_scope=unit"]]
    assert r["notes"] == ["the checkpoint could not be read (rc=0), so its anchor was not checked"]


@pytest.mark.parametrize("args", [["--record-q3", "end-to-end"], ["--record-q2", "  "],
                                  ["--record-q2", "x", "--artifact", "a.md"], ["--record-q3", "unit", "--no-write"],
                                  ["--record-q3", "unit", "--summary-file", "n.md"],
                                  ["--record-q2", "x", "--status", "skipped"]])
def test_record_usage_errors_exit_2_and_write_nothing(args, monkeypatch, capsys):
    def never(*_a, **_k):
        raise AssertionError("a usage error ran a script")

    monkeypatch.setattr(vp, "run_script", never)
    monkeypatch.setattr(vp, "preflight", never)
    assert vp.main(["--goal", "g-1-1", *args]) == 2
    assert "VERIFY" not in capsys.readouterr().out


def test_the_cli_records_through_the_runner_on_a_worker_with_no_summary_file(tmp_path, monkeypatch, capsys):
    """Record mode reads no table, so the worker's --summary-file stop does not apply; rc follows the writes."""
    monkeypatch.setenv("BODY_ROLE", "worker")
    h = Harness(tmp_path)
    monkeypatch.setattr(vp, "run_script", h)
    monkeypatch.setattr(vp, "preflight", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("ran checks")))
    assert vp.main(["--goal", "g-1-1", "--record-q2", Q2_MODE, "--record-q3", "unit"]) == 0
    assert capsys.readouterr().out.startswith("VERIFY RECORD g-1-1 (world): 4 write(s) made")
    h = Harness(tmp_path, overrides={"execution-diary.sh": (1, "", "boom")})
    monkeypatch.setattr(vp, "run_script", h)
    assert vp.main(["--goal", "g-1-1", "--json", "--record-q3", "unit"]) == 4
    assert json.loads(capsys.readouterr().out)["write_failures"]


def test_the_verify_skill_records_q2_and_q3_with_the_flags_and_types_no_hand_write():
    skill = (PROJECT_ROOT / ".claude" / "skills" / "aspirations-verify" / "SKILL.md").read_text(encoding="utf-8")
    q2 = skill.split("- **On Q2 PASS**", 1)[1].split("**Q3 INTEGRATION SCOPE**", 1)[0]
    q3 = skill.split("- **On Q3 assessed**", 1)[1].split("**Q4 ENTITY-FACT PROVENANCE**", 1)[0]
    # Single quotes: inside double quotes bash drops a backticked or $ word, with rc 0.
    assert "--record-q2 '<one-liner, no apostrophe>'" in q2 and "--record-q3 <unit|integration>" in q3
    assert "phase_progress.q2_passed" not in skill and "phase_progress.q3_scope" not in skill
    assert set(vp.Q3_SCOPES) == {"unit", "integration"}
