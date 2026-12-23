#!/usr/bin/env python3
"""The boot report's readiness gates and its journal block, computed once.

/boot Step 3 had the model fill six YES/NO readiness gates with counts and
name a stage; Step 11 had it append a seven-line "## Boot" block to today's
journal .md by hand. Every gate and five of the block's lines are store reads.
This script does the reads and the arithmetic; the model keeps the focus line,
the alert list (Step 8) and any domain-specific gates of its own.

  readiness [--json]
      The Step 3 table. Gates (counts from the named reads):
        Domain Knowledge     leaves with article_count > 0   (tree-read.sh --leaves)
        First Research       pipeline records, every stage    (pipeline-read.sh --counts)
        Evaluation Tested    records past `discovered`        (same)
        Resolution Checking  CONFIRMED/CORRECTED, live+archive union
                                                              (pipeline-read.sh --accuracy total_resolved)
        Accuracy Baseline    that total >= 10
        Pattern Extraction   pattern signatures               (pattern-signatures-read.sh --count)
      Stage: the bands are half-open, the rule _competence.STAGE_BANDS uses for
      the developmental stage: 0-2 BOOTSTRAPPING, 3-4 OPERATIONAL, 5 LEARNING,
      6 MATURE. (The skill's old table listed LEARNING as 5-6 and MATURE as 6,
      so six gates fitted both.)

  journal --stdin          (or --focus "<one line>" --alerts "<count> (<brief list>)")
      --stdin reads the focus and the alerts, one line each, so a "$" or an
      apostrophe in either never meets the shell.
      Builds the block (Pipeline, Accuracy, Readiness, Focus, Alerts, Stage,
      Curriculum, Self) and appends it through
      `journal-append.sh --block "Boot — HH:MM" --body-file -`, then reads the
      day file back. Stage and exploration budget come from
      <agent>/developmental-stage.yaml (overall_stage,
      current_assessment.exploration_budget); Curriculum from
      curriculum-status.sh; Self is the first sentence of <agent>/self.md's body.
      A field whose store cannot be read says "unavailable (<why>)": one bad
      store never costs the boot its record.

Exit codes: 0 done; 2 the arguments are wrong, no agent is bound, or (readiness)
a read failed: a gate is never read as NO from a store that was not read; 3 the
block was not found in the day file after the append.
"""

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ACCURACY_BASELINE = 10
STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")
# (label, exclusive upper bound on gates passed); None = no upper bound.
READINESS_BANDS = [("BOOTSTRAPPING", 3), ("OPERATIONAL", 5), ("LEARNING", 6), ("MATURE", None)]
SELF_MAX = 240


class ReadError(Exception):
    pass


def default_run(cmd, stdin=None):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT), input=stdin)
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def _read_json(run, script, *args):
    what = " ".join((script,) + args)
    try:
        rc, so, se = run(_bash(script, *args))
    except Exception as e:  # noqa: BLE001 - reported, never read as a zero
        raise ReadError("%s could not run: %s" % (what, e))
    if rc != 0:
        raise ReadError("%s rc=%s: %s" % (what, rc, (se or so or "").strip()[:200]))
    try:
        return json.loads(so or "")
    except ValueError:
        raise ReadError("%s: output is not JSON (%d bytes)" % (what, len(so or "")))


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def stage_for(passed):
    for label, upper in READINESS_BANDS:
        if upper is None or passed < upper:
            return label
    return READINESS_BANDS[-1][0]


def pipeline_reads(run):
    counts = _read_json(run, "pipeline-read.sh", "--counts")
    if not isinstance(counts, dict) or any(_int(counts.get(s)) is None for s in STAGES):
        raise ReadError("pipeline-read.sh --counts: expected an integer for each of " + ", ".join(STAGES))
    acc = _read_json(run, "pipeline-read.sh", "--accuracy")
    if not isinstance(acc, dict):
        raise ReadError("pipeline-read.sh --accuracy: expected an object")
    if _int(acc.get("total_resolved")) is None:
        # The daemon answers {} when the pipeline meta file is absent. That is a
        # zero only when the pipeline holds no record at all.
        if sum(counts[s] for s in STAGES) == 0:
            acc = {"total_resolved": 0, "accuracy_pct": 0.0}
        else:
            raise ReadError("pipeline-read.sh --accuracy: no total_resolved while the pipeline holds records")
    return counts, acc


def readiness(run=None):
    """The six gates. Raises ReadError when any read fails."""
    run = run or default_run
    leaves = _read_json(run, "tree-read.sh", "--leaves")
    if not isinstance(leaves, list):
        raise ReadError("tree-read.sh --leaves: expected a list")
    leaves = [l for l in leaves if isinstance(l, dict)]
    populated = sum(1 for l in leaves
                    if isinstance(l.get("article_count"), (int, float))
                    and not isinstance(l.get("article_count"), bool) and l["article_count"] > 0)
    counts, acc = pipeline_reads(run)
    pats = _read_json(run, "pattern-signatures-read.sh", "--count")
    n_pat = _int(pats.get("count")) if isinstance(pats, dict) else None
    if n_pat is None:
        raise ReadError("pattern-signatures-read.sh --count: no integer count")
    total = sum(counts[s] for s in STAGES)
    evaluated = total - counts["discovered"]
    resolved = acc["total_resolved"]
    gates = [
        {"gate": "Domain Knowledge", "passed": populated > 0, "count": populated,
         "notes": "Leaves with articles: %d of %d" % (populated, len(leaves))},
        {"gate": "First Research Completed", "passed": total > 0, "count": total,
         "notes": "Topics/hypotheses discovered: %d" % total},
        {"gate": "Evaluation Tested", "passed": evaluated > 0, "count": evaluated,
         "notes": "Hypotheses evaluated: %d" % evaluated},
        {"gate": "Resolution Checking", "passed": resolved > 0, "count": resolved,
         "notes": "Hypotheses resolved: %d" % resolved},
        {"gate": "Accuracy Baseline", "passed": resolved >= ACCURACY_BASELINE, "count": resolved,
         "notes": "Need %d+ resolved (have %d)" % (ACCURACY_BASELINE, resolved)},
        {"gate": "Pattern Extraction", "passed": n_pat > 0, "count": n_pat,
         "notes": "Patterns documented: %d" % n_pat},
    ]
    passed = sum(1 for g in gates if g["passed"])
    return {"gates": gates, "passed": passed, "total": len(gates), "stage": stage_for(passed),
            "pipeline": counts, "accuracy": acc}


def render_readiness(r):
    lines = ["## Hypothesis Readiness", "",
             "| Gate | Status | Notes |", "|------|--------|-------|"]
    for g in r["gates"]:
        lines.append("| %s | %s | %s |" % (g["gate"], "YES" if g["passed"] else "NO", g["notes"]))
    lines += ["", "Overall: %d/%d gates passed — %s" % (r["passed"], r["total"], r["stage"])]
    return "\n".join(lines)


def _default_agent_dir():
    from _paths import AGENT_DIR
    if AGENT_DIR is None:
        raise ReadError("no agent bound (AGENT_DIR unresolved)")
    return Path(AGENT_DIR)


def stage_line(agent_dir):
    path = agent_dir / "developmental-stage.yaml"
    if not path.exists():
        return "not assessed (developmental-stage.yaml absent)"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ReadError("developmental-stage.yaml unreadable: %s" % e)
    if not isinstance(doc, dict):
        raise ReadError("developmental-stage.yaml: expected a mapping")
    ca = doc.get("current_assessment") if isinstance(doc.get("current_assessment"), dict) else {}
    stage = doc.get("overall_stage") or ca.get("stage") or "not assessed"
    budget = ca.get("exploration_budget")
    if isinstance(budget, (int, float)) and not isinstance(budget, bool):
        return "%s (exploration budget %d%%)" % (stage, round(budget * 100))
    return "%s (exploration budget not assessed)" % stage


def curriculum_line(run):
    c = _read_json(run, "curriculum-status.sh")
    if not isinstance(c, dict) or c.get("error"):
        raise ReadError("curriculum-status.sh: %s" % (c.get("error") if isinstance(c, dict) else "expected an object"))
    if not c.get("configured"):
        return "not configured"
    return "%s (%s/%s gates)" % (c.get("stage_name") or c.get("current_stage"),
                                 c.get("gates_passed"), c.get("gates_total"))


def self_line(agent_dir):
    """The first sentence of self.md's body (after the YAML front matter)."""
    path = agent_dir / "self.md"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "not configured (self.md absent)"
    except OSError as e:
        raise ReadError("self.md unreadable: %s" % e)
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        lines = lines[end + 1:] if end is not None else []
    para = []
    for line in lines:
        s = line.strip()
        if not s:
            if para:
                break
            continue
        if s.startswith("#") and not para:
            continue
        para.append(s)
    if not para:
        return "not configured (self.md has no body)"
    text = " ".join(para)
    m = re.search(r"[.!?](\s|$)", text)
    sentence = text[:m.start() + 1] if m else text
    if len(sentence) > SELF_MAX:
        sentence = sentence[:SELF_MAX - 1].rstrip() + "…"
    return sentence


def readiness_texts(r):
    """What the Pipeline, Accuracy and Readiness lines say."""
    p, a = r["pipeline"], r["accuracy"]
    pct = a.get("accuracy_pct")
    pct = "%s%%" % pct if isinstance(pct, (int, float)) and not isinstance(pct, bool) else "n/a"
    return [", ".join("%d %s" % (p[s], s) for s in STAGES),
            "%s overall (%d hypotheses)" % (pct, a["total_resolved"]),
            "%d/%d gates (%s)" % (r["passed"], r["total"], r["stage"])]


def block_body(texts, focus, alerts, stage, curriculum, self_text):
    pipeline, accuracy, gates = texts
    return "\n".join([
        "Pipeline: " + pipeline,
        "Accuracy: " + accuracy,
        "Readiness: " + gates,
        "Focus: " + focus,
        "Alerts: " + alerts,
        "Stage: " + stage,
        "Curriculum: " + curriculum,
        "Self: " + self_text,
    ]) + "\n"


def _day_file(agent_dir, now):
    return agent_dir / "journal" / now.strftime("%Y") / now.strftime("%m") / (now.strftime("%Y-%m-%d") + ".md")


def _count(path, needle):
    try:
        return path.read_text(encoding="utf-8").count(needle)
    except FileNotFoundError:
        return 0


def journal(focus, alerts, run=None, agent_dir=None, now=None):
    """Write the block. Returns (exit code, message)."""
    run = run or default_run
    for name, v in (("--focus", focus), ("--alerts", alerts)):
        if not v or not v.strip() or "\n" in v or "\r" in v:
            return 2, "%s must be one non-empty line" % name
    try:
        agent_dir = agent_dir or _default_agent_dir()
    except ReadError as e:
        return 2, "no block written: %s" % e

    def field(read):
        try:
            return read()
        except ReadError as e:
            return "unavailable (%s)" % " ".join(str(e).split())[:200]

    texts = field(lambda: readiness_texts(readiness(run)))
    if isinstance(texts, str):  # one failed read behind three lines: say why once
        texts = [texts, "unavailable", "unavailable"]
    body = block_body(texts, focus.strip(), alerts.strip(), field(lambda: stage_line(agent_dir)),
                      field(lambda: curriculum_line(run)), field(lambda: self_line(agent_dir)))
    now = now or datetime.datetime.now()
    title = "Boot — " + now.strftime("%H:%M")
    needle = "## %s\n%s" % (title, body)
    predicted = _day_file(agent_dir, now)
    before = _count(predicted, needle)
    try:
        rc, so, se = run(_bash("journal-append.sh", "--block", title, "--body-file", "-"), stdin=body)
    except Exception as e:  # noqa: BLE001
        return 3, "journal-append.sh could not run: %s" % e
    # The wrapper names the day file it chose (file=<agent>/journal/YYYY/MM/<day>.md);
    # read that day under this agent dir, so a midnight between the two clocks
    # cannot point the read-back at the wrong day.
    m = re.search(r"\bfile=\S*/journal/(\d{4})/(\d{2})/(\d{4}-\d{2}-\d{2})\.md", so or "")
    landed = agent_dir / "journal" / m.group(1) / m.group(2) / (m.group(3) + ".md") if m else predicted
    if landed != predicted:
        before = 0
    after = _count(landed, needle)
    if rc != 0 or after != before + 1:
        return 3, "the boot block is not in %s (journal-append rc=%s, %d copies before, %d after): %s" % (
            landed, rc, before, after, ((se or "") + (so or "")).strip()[:300])
    return 0, "%s\nwritten to %s" % (needle, landed)


def main(argv=None, run=None, agent_dir=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("readiness", help="the Step 3 readiness gates")
    rp.add_argument("--json", action="store_true", help="print one JSON object")
    jp = sub.add_parser("journal", help="append the Step 11 boot block")
    jp.add_argument("--stdin", action="store_true", help="read the focus and the alerts, one line each")
    jp.add_argument("--focus", help="today's recommended focus, one line")
    jp.add_argument("--alerts", help="alert count and brief list, one line")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    if args.cmd == "readiness":
        try:
            r = readiness(run)
        except ReadError as e:
            print("boot-report readiness: %s" % e, file=sys.stderr)
            return 2
        print(json.dumps(r, ensure_ascii=False, sort_keys=True) if args.json else render_readiness(r))
        return 0
    if args.stdin:
        given = [ln for ln in sys.stdin.read().splitlines() if ln.strip()]
        if len(given) != 2 or args.focus or args.alerts:
            print("boot-report journal: --stdin takes two lines, the focus then the alerts, and no "
                  "--focus or --alerts (got %d lines)" % len(given), file=sys.stderr)
            return 2
        args.focus, args.alerts = given
    rc, msg = journal(args.focus, args.alerts, run=run, agent_dir=agent_dir)
    print(msg, file=sys.stdout if rc == 0 else sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
