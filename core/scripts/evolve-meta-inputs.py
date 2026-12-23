#!/usr/bin/env python3
"""evolve-meta-inputs.py — two inputs of aspirations-evolve Step 0.7, decided.

Step 0.7 (Meta-Strategy Evaluation) had the model do two pieces of bookkeeping
by hand on every evolve:

  1. Read `agents/<agent>/weakness-report.yaml` whole and keep the weaknesses
     with severity HIGH and status active. The report is ~150-172 KB per agent
     (the `signal_baseline` block dwarfs the `weaknesses:` list) and the answer
     is usually one or two rows.
  2. Run `meta-experiment.sh list --active` and `list --completed` and decide
     whether to start the A/A noise check: needed when there is no active
     experiment and no completed experiment of kind `aa` whose outcome is
     `aa_within_noise` or `aa_false_signal` (meta-strategies.md).

Both are field tests, so this script applies them and prints one JSON object:

  high_active      the HIGH active weaknesses (evidence left out; it is the
                   bulk of each row and Step 0.7 does not read it), or null
                   when the report could not be read
  weakness_report  path, status (ok | absent | unreadable), reason, total,
                   malformed (non-mapping rows skipped)
  aa               needed (true | false | null when either list was
                   unreadable), reason, active, completed_aa, stuck
                   (`list --active`'s zero-sample warning, passed through)
  errors           one line per source that could not be read

With --context it also prints `context`: the parsed output of Step 0.7's six
fixed reads, each run through the wrapper the step called by hand (item 436):

  velocity           velocity-window.sh --last 20 --json
  impk               meta-impk.sh compute --window 10
  cooldown           meta-backpressure.sh cooldown-check --window 20
  dead_ends          meta-dead-ends.sh read --active
  credit_assignment  meta-read.sh credit-assignment.yaml --json (the whole file)
  generations        meta-generations.sh status

Nothing in them is filtered or judged here. A read that fails, is not JSON or
has the wrong top-level shape is null, never an empty list or a zero, with one
line in `errors` naming it. Without the flag the output is unchanged.

An absent report is not an error: today's step skips it (`IF file_exists`).
A report that will not parse, or has no `weaknesses:` list, is: the model then
reads the file as before. The experiment lists are read through
`meta-experiment.sh`, the same daemon path the step used, and a failed or
non-JSON list leaves `aa.needed` null, so a blind read can never start an A/A.

Exit 0 every source read; 1 a source unreadable (named in `errors`, the rest
still printed); 2 usage.

Usage: evolve-meta-inputs.sh [--report <weakness-report.yaml>] [--context]
       python3 evolve-meta-inputs.py --selftest
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

AA_SETTLED = ("aa_within_noise", "aa_false_signal")
KEEP = ("id", "type", "severity", "status", "description", "first_detected",
        "last_confirmed", "times_confirmed", "remediation")
# --context: (key, wrapper, args, top-level type or None for any), in Step 0.7's order.
CONTEXT = (
    ("velocity", "velocity-window.sh", ("--last", "20", "--json"), dict),
    ("impk", "meta-impk.sh", ("compute", "--window", "10"), dict),
    ("cooldown", "meta-backpressure.sh", ("cooldown-check", "--window", "20"), dict),
    ("dead_ends", "meta-dead-ends.sh", ("read", "--active"), list),
    ("credit_assignment", "meta-read.sh", ("credit-assignment.yaml", "--json"), None),
    ("generations", "meta-generations.sh", ("status",), dict),
)


def high_active(report_path):
    """(rows or None, meta dict, error or None) for the weakness report."""
    meta = {"path": str(report_path), "status": "ok", "reason": None,
            "total": 0, "malformed": 0}
    if not report_path.exists():
        meta.update(status="absent", reason="no report yet")
        return [], meta, None
    try:
        import yaml
        data = yaml.safe_load(report_path.read_text(encoding="utf-8"))
    except Exception as e:  # unreadable bytes or YAML error alike
        why = f"unparseable ({type(e).__name__})"
        meta.update(status="unreadable", reason=why)
        return None, meta, f"weakness report {report_path}: {why}"
    ws = data.get("weaknesses") if isinstance(data, dict) else None
    if not isinstance(ws, list):
        why = "no `weaknesses:` list"
        meta.update(status="unreadable", reason=why)
        return None, meta, f"weakness report {report_path}: {why}"
    rows = []
    for w in ws:
        if not isinstance(w, dict):
            meta["malformed"] += 1
            continue
        if (str(w.get("severity") or "").strip().upper() == "HIGH"
                and str(w.get("status") or "").strip().lower() == "active"):
            rows.append({k: w[k] for k in KEEP if k in w})
    meta["total"] = len(ws)
    return rows, meta, None


def _run(argv):
    """(rc, stdout, stderr); an OSError or timeout is rc 127."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)
    return p.returncode, p.stdout, p.stderr


def _list(which, runner):
    """(parsed list output or None, error or None) for meta-experiment list."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv[0]
    rc, out, err = runner(bash_cmd(HERE / "meta-experiment.sh", "list", f"--{which}"))
    tail = (err or "").strip().splitlines()[-1:] or [""]
    if rc != 0:
        return None, f"meta-experiment.sh list --{which}: exit {rc} {tail[0]}".rstrip()
    try:
        d = json.loads(out)
    except ValueError:
        return None, f"meta-experiment.sh list --{which}: not JSON"
    if not isinstance(d, dict) or not isinstance(d.get("experiments"), list):
        return None, f"meta-experiment.sh list --{which}: no `experiments` list"
    return d, None


def _context_read(script, args, kind, runner):
    """(parsed output or None, error or None) for one --context read."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv[0]
    rc, out, err = runner(bash_cmd(HERE / script, *args))
    name = " ".join((script,) + tuple(args))
    tail = (err or "").strip().splitlines()[-1:] or [""]
    if rc != 0:
        return None, f"{name}: exit {rc} {tail[0]}".rstrip()
    try:
        d = json.loads(out)
    except ValueError:
        return None, f"{name}: not JSON"
    if kind is not None and not isinstance(d, kind):
        return None, f"{name}: top level is {type(d).__name__}, expected {kind.__name__}"
    return d, None


def aa_decision(active, completed):
    """The Step 0.7 A/A predicate over the two list outputs (None = unread)."""
    out = {"needed": None, "reason": None, "active": [], "completed_aa": [],
           "stuck": []}
    if active is not None:
        out["active"] = [{k: e.get(k) for k in ("id", "kind", "strategy_file",
                                                "field", "created", "total_goals")}
                         for e in active["experiments"] if isinstance(e, dict)]
        out["stuck"] = active.get("stuck") or []
    if completed is not None:
        out["completed_aa"] = [{k: e.get(k) for k in ("id", "outcome", "resolved")}
                               for e in completed["experiments"]
                               if isinstance(e, dict) and e.get("kind") == "aa"]
    if active is None or completed is None:
        out["reason"] = "an experiment list was unreadable; not decided"
        return out
    settled = [e["id"] for e in out["completed_aa"] if e.get("outcome") in AA_SETTLED]
    if active["experiments"]:
        out["needed"] = False
        out["reason"] = f"{len(active['experiments'])} active experiment(s)"
    elif settled:
        out["needed"] = False
        out["reason"] = f"completed A/A settled: {', '.join(map(str, settled))}"
    else:
        out["needed"] = True
        out["reason"] = ("no active experiment and no completed A/A at "
                         + " or ".join(AA_SETTLED))
    return out


def collect(report_path, runner=_run, context=False):
    rows, meta, rerr = high_active(report_path)
    active, aerr = _list("active", runner)
    completed, cerr = _list("completed", runner)
    errors = [e for e in (rerr, aerr, cerr) if e]
    result = {"high_active": rows, "weakness_report": meta,
              "aa": aa_decision(active, completed), "errors": errors}
    if context:
        result["context"] = {}
        for key, script, args, kind in CONTEXT:
            result["context"][key], err = _context_read(script, args, kind, runner)
            if err:
                errors.append(err)
    return result


def _default_report():
    from _paths import AGENT_DIR  # honours the MIND_AGENT_DIR seam (guard-2985)
    return None if AGENT_DIR is None else Path(AGENT_DIR) / "weakness-report.yaml"


def main(argv=None, runner=_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--report", help="weakness-report.yaml to read "
                    "(default: the bound agent's)")
    ap.add_argument("--context", action="store_true",
                    help="also print Step 0.7's six fixed reads under `context`")
    ap.add_argument("--selftest", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2
    if args.selftest:
        return _selftest()
    path = Path(args.report) if args.report else _default_report()
    if path is None:
        print("evolve-meta-inputs: no agent bound (MIND_AGENT unset) and no --report",
              file=sys.stderr)
        return 2
    result = collect(path, runner, context=args.context)
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False, default=str))
    return 1 if result["errors"] else 0


def _selftest():
    def lists(active, completed, fail=None):
        def runner(argv):
            which = argv[-1].lstrip("-")
            if which == fail:
                return 3, "", "daemon down"
            return 0, json.dumps({"count": 0, "experiments":
                                  active if which == "active" else completed}), ""
        return runner

    aa_ok = {"id": "exp-1", "kind": "aa", "outcome": "aa_within_noise"}
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "weakness-report.yaml"
        rep.write_text(
            "signal_baseline: {captured_at: null}\n"
            "weaknesses:\n"
            "  - {id: wk-001, severity: HIGH, status: active, evidence: {x: 1}}\n"
            "  - {id: wk-002, severity: HIGH, status: addressed}\n"
            "  - {id: wk-003, severity: MEDIUM, status: active}\n"
            "  - not-a-mapping\n", encoding="utf-8")
        r = collect(rep, lists([], []))
        assert [w["id"] for w in r["high_active"]] == ["wk-001"], r
        assert "evidence" not in r["high_active"][0]
        assert r["weakness_report"]["malformed"] == 1 and not r["errors"]
        assert r["aa"]["needed"] is True
        assert collect(rep, lists([{"id": "exp-2"}], []))["aa"]["needed"] is False
        assert collect(rep, lists([], [aa_ok]))["aa"]["needed"] is False
        other = dict(aa_ok, outcome="inconclusive")
        assert collect(rep, lists([], [other]))["aa"]["needed"] is True
        ab = {"id": "exp-3", "kind": "ab", "outcome": "aa_within_noise"}
        assert collect(rep, lists([], [ab]))["aa"]["needed"] is True
        blind = collect(rep, lists([], [], fail="completed"))
        assert blind["aa"]["needed"] is None and len(blind["errors"]) == 1
        absent = collect(Path(td) / "none.yaml", lists([], []))
        assert absent["high_active"] == [] and not absent["errors"]
        assert absent["weakness_report"]["status"] == "absent"
        rep.write_text("weaknesses: [\n", encoding="utf-8")
        bad = collect(rep, lists([], []))
        assert bad["high_active"] is None and bad["errors"]
        assert bad["aa"]["needed"] is True
        assert "context" not in bad

        def ctx_runner(argv):
            if Path(argv[-3]).name == "meta-experiment.sh":
                return lists([], [])(argv)
            if Path(argv[1]).name == "meta-dead-ends.sh":
                return 0, "[]", ""
            if Path(argv[1]).name == "meta-impk.sh":
                return 3, "", "no daemon"
            return 0, "{}", ""
        c = collect(Path(td) / "none.yaml", ctx_runner, context=True)
        assert c["context"]["dead_ends"] == [] and c["context"]["impk"] is None
        assert c["errors"] == ["meta-impk.sh compute --window 10: exit 3 no daemon"]
    print("evolve-meta-inputs selftest: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
