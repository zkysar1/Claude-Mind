#!/usr/bin/env python3
"""Pre-pass for /fresh-eyes-tree --cadence: decide `no_change` from counts alone.

The full review loads the series memory, five instruments and a synthesis step
every 200 world goals. When none of the instruments has anything to say, the
model's only output is "no change". This script checks that case first, from the
same instruments the review reads, and prints one verdict line:

    PREPASS: no_change  -- every check below is quiet; skip the briefing
    PREPASS: review     -- at least one check fired or could not be read

`no_change` needs ALL of:
  1. l1-skew-check: `any_flagged` is false.
  2. l1-emergence-detector: no S4 candidate, no S6 leak, and S7 either
     `balanced` or `imbalanced` with only `stable-reference` findings
     (the healthy signal; `hot` and `stagnating` go to review, and so do
     `no_data`, `no_tree` and `data_sparse`, where the instrument is blind).
  3. tree_growth_log: no L1_* row dated on or after the last team fire.
  4. Lost-window join (Phase 2.0b): the team stamp's world count minus the
     newest assessment heading's world count is below the cadence.
  5. The assessments child is under 70% of the Read cap (the cap step's
     trigger), so no archive is due this pass.

Anything unreadable is a `review`, never a `no_change`: a blind check must not
render as a quiet one (guard-1974). With --json the script prints the inputs,
the reasons and, on `no_change`, the assessment entry to append.

Exit 0 on both verdicts; read the PREPASS line, not the exit code.

--briefing prints the six instrument readings of /fresh-eyes-tree Phases
2.1-2.4 instead of the verdict, each under its own `## ` heading, with the same
commands, arguments and windows the skill's per-step calls use (see
briefing()). A reading that fails, times out or cannot be parsed prints
"<reading>: not read (<reason>)", never an empty table or a zero. It runs no
verdict and prints no PREPASS line: that is Phase 1.2's, and a review the user
forced skips 1.2. Exit 0; read each section.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

SLOT = "last_fresh_eyes_tree_review"
ASSESSMENTS_KEY = "l1-taxonomy-health-assessments"
CAP_TOKENS = 25000
CAP_TRIGGER = 0.70
HEADING_RE = re.compile(
    r"^###\s+(\d{4}-\d{2}-\d{2})\s+\S+\s+world-count\s+(\d+)", re.MULTILINE)


def decide(inp: dict) -> dict:
    """Pure decision over gathered inputs. Missing input -> review."""
    reasons = []
    skew = inp.get("skew")
    if not isinstance(skew, dict):
        reasons.append("skew check unreadable")
    elif skew.get("any_flagged") is not False:
        reasons.append("L1 skew flagged")

    em = inp.get("emergence")
    if not isinstance(em, dict):
        reasons.append("emergence detector unreadable")
        s7_status = None
    else:
        if em.get("s4_new_l1_candidates") != []:
            reasons.append("S4 new-L1 candidate")
        if em.get("s6_cross_domain_leaks") != []:
            reasons.append("S6 cross-domain leak")
        s7 = em.get("s7_reparent_signals")
        s7_status = s7.get("status") if isinstance(s7, dict) else None
        if s7_status == "imbalanced":
            sigs = {f.get("signal") for f in s7.get("findings") or []}
            if sigs - {"stable-reference"}:
                reasons.append("S7 " + ",".join(sorted(s for s in sigs if s)))
        elif s7_status != "balanced":
            reasons.append("S7 status " + str(s7_status))

    stamp = inp.get("stamp")
    stamp_date = None
    stamp_count = None
    if not isinstance(stamp, dict):
        reasons.append("no team stamp")
    else:
        stamp_date = str(stamp.get("timestamp") or "")[:10] or None
        stamp_count = stamp.get("world_goals_count_at_last_fire")
        if stamp_date is None or not isinstance(stamp_count, int):
            reasons.append("team stamp incomplete")

    log = inp.get("growth_log")
    if not isinstance(log, list):
        reasons.append("growth log unreadable")
    elif stamp_date:
        new_l1 = [r for r in log if isinstance(r, dict)
                  and str(r.get("op", "")).startswith("L1_")
                  and str(r.get("date", "")) >= stamp_date]
        if new_l1:
            reasons.append("L1 op since last fire")

    entry_count = inp.get("entry_count")
    cadence = inp.get("cadence")
    if not isinstance(entry_count, int):
        reasons.append("no world-count assessment heading")
    elif isinstance(stamp_count, int) and isinstance(cadence, int):
        if stamp_count - entry_count >= cadence:
            reasons.append("lost window: last fire left no entry")
    else:
        reasons.append("cadence unreadable")

    pct = inp.get("cap_pct")
    if not isinstance(pct, (int, float)):
        reasons.append("assessments size unreadable")
    elif pct >= CAP_TRIGGER * 100:
        reasons.append("assessments over 70% of cap")

    out = {"verdict": "review" if reasons else "no_change", "reasons": reasons,
           "s7_status": s7_status, "stamp_date": stamp_date,
           "stamp_count": stamp_count, "entry_count": entry_count,
           "cap_pct": pct}
    if not reasons:
        out["entry"] = (
            "### {d} -- world-count {w}\n"
            "Pre-pass no_change ({a}): L1 skew unflagged; S4 0, S6 0, S7 {s7}; "
            "no L1 op since {sd}; series continuous (last entry {ec}, last fire "
            "{sc}); this child at {p:.1f}% of the Read cap. Briefing not assembled."
        ).format(d=inp.get("today"), w=inp.get("world_count"),
                 a=inp.get("agent") or "unknown", s7=s7_status, sd=stamp_date,
                 ec=entry_count, sc=stamp_count, p=pct)
    return out


def _run_json(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def gather() -> dict:
    import os
    inp = {"today": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
           "agent": os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")}
    for key, cmd in (("skew", bash_cmd(SCRIPTS / "l1-skew-check.sh")),
                     ("emergence", bash_cmd(SCRIPTS / "l1-emergence-detector.sh"))):
        try:
            inp[key] = _run_json(cmd)
        except Exception:
            inp[key] = None
    try:
        spec = importlib.util.spec_from_file_location(
            "fecc", SCRIPTS / "fresh-eyes-cadence-check.py")
        fecc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fecc)
        inp["stamp"] = fecc.team_stamp_value(SLOT)
        inp["world_count"] = fecc.count_completed_goals(world_only=True)
        import yaml
        cfg = yaml.safe_load((SCRIPTS.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8"))
        inp["cadence"] = int(cfg["fresh_eyes_tree"]["goal_cadence"])
    except Exception:
        inp.setdefault("stamp", None)
    try:
        from tree import safe_read_tree, resolve_node_path, CHARS_PER_TOKEN
        tree = safe_read_tree()
        inp["growth_log"] = tree.get("tree_growth_log") or []
        node = (tree.get("nodes") or {}).get(ASSESSMENTS_KEY) or {}
        text = resolve_node_path(node["file"]).read_text(encoding="utf-8")
        heads = HEADING_RE.findall(text)
        if heads:
            inp["entry_count"] = int(heads[-1][1])  # oldest-first: newest is last
        inp["cap_pct"] = 100.0 * (len(text) / CHARS_PER_TOKEN) / CAP_TOKENS
    except Exception:
        pass
    return inp


# ---------------------------------------------------------------- --briefing
BRIEF_TIMEOUT = 300
PICK_TAIL = 500          # Phase 2.2: the last 500 pick-log lines
GROWTH_TAIL = 30         # Phase 2.3: the last 30 tree_growth_log rows
RESTRUCTURE_SHOWN = 15   # Phase 2.2b: `| head -15`
WINDOW_14D = 1209600     # 14 days, in seconds
WINDOW_60D = 5184000     # 60 days, in seconds
RESTRUCTURE_RE = re.compile(
    r"decompose|distill|reparent|prune|split.*node|tree maintain", re.IGNORECASE)
GIT_LOG = ["git", "log", "--all", "--date=short", "--format=%ct %h %ad %s"]


class Unread(Exception):
    """A reading that could not be taken; its text is the reason."""


def _default_runner(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _run_text(runner, cmd) -> str:
    """Run one instrument; return its stdout, or raise Unread with the reason."""
    try:
        r = runner(cmd, BRIEF_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Unread("timed out after {}s".format(BRIEF_TIMEOUT))
    except Exception as e:
        raise Unread("could not run: {}: {}".format(type(e).__name__, e))
    if r.returncode != 0:
        tail = [ln for ln in (r.stderr or "").splitlines() if ln.strip()]
        raise Unread("exit {}{}".format(
            r.returncode, ": " + tail[-1].strip()[:200] if tail else ""))
    if not (r.stdout or "").strip():
        raise Unread("exit 0 with no output")
    return r.stdout.rstrip("\n")


def _run_json_text(runner, cmd) -> str:
    out = _run_text(runner, cmd)
    try:
        json.loads(out)
    except ValueError as e:
        raise Unread("output is not JSON ({})".format(e))
    return out


def pick_rate(meta_dir) -> str:
    """Phase 2.2 (S9): the skill's pick-rate program, run in-process.

    Same file, window and keys: the last 500 lines of <meta>/l1-pick-log.jsonl,
    counted by `l1`, `decision_type` and `source` (missing -> 'unknown'). An
    absent log prints today's `entries: 0` JSON and says so. A line that is not
    JSON, or a row without `l1` / `decision_type`, raises Unread: the program
    raised there too, and a smaller count would hide it.
    """
    from collections import Counter
    if meta_dir is None:
        raise Unread("META_DIR unresolved")
    log = Path(meta_dir) / "l1-pick-log.jsonl"
    if not log.exists():
        return (json.dumps({'entries': 0, 'pick_rate': {}, 'decision_types': {}})
                + "\n(no log at {})".format(log))
    try:
        lines = log.read_text(encoding='utf-8').splitlines()
    except (OSError, ValueError) as e:
        raise Unread("{}: {}".format(type(e).__name__, e))
    recent = []
    for n, line in enumerate(lines[-PICK_TAIL:], 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            recent.append((e['l1'], e['decision_type'], e.get('source') or 'unknown'))
        except (ValueError, KeyError, TypeError, AttributeError) as err:
            raise Unread("row {} of the last {}: {}: {}".format(
                n, PICK_TAIL, type(err).__name__, err))
    pick_rate = Counter(r[0] for r in recent)
    decision_types = Counter(r[1] for r in recent)
    sources = Counter(r[2] for r in recent)
    return json.dumps({
        'entries': len(recent),
        'pick_rate': dict(pick_rate.most_common()),
        'decision_types': dict(decision_types),
        'sources': dict(sources),
    })


def restructure(runner, now: int) -> str:
    """Phase 2.2b: the MANDATORY git cross-check — S9 CANNOT SEE RESTRUCTURE OPS
    (Decision Rule 12, 2026-07-31).

    Lists the restructure commits by committer timestamp over 14 days, and over
    60 days when the 14-day window holds none: each window prints its row count
    and its first 15 rows. One `git log` walk serves both windows; they differ
    only in the cutoff. A failed or empty `git log`, or a line without a
    committer timestamp, raises Unread: never zero rows.

    The skill's reasons for this step, moved here with the code (item 510):

    The pick-log (Phase 2.2, S9) is add-child-shaped: measured at 183 rows it held
    add-child 99 / batch-add-child 83 / test 1 and ZERO decompose/reparent/prune-typed
    rows in its entire history. So its `tree-maintain-decompose` source count can only
    ever sit still, and reading that stillness as "the restructure lane is idle" is a
    confident wrong answer the instrument will support forever.

    This is not hypothetical. That count has been frozen at 32 since 2026-05-28 and
    the series filed it as an "observability note" on 07-01, 07-11 and 07-26 without
    checking git. The 2026-07-31 pass went further and wrote a full "the tree has not
    restructured in 64 days, it accretes but cannot rebalance" finding — and filed a
    goal on it — while git showed a vinheim-web-stack decompose (07-28), a /tree
    maintain decompose+distill sweep (07-30), a directive-lane-series distill at 219%
    of cap (07-30), a nine-over-cap-node census (07-30), and the discovery+repair that
    /tree maintain DISTILL was FULLY INERT (07-30). It was caught by a git probe run
    for an unrelated reason, so treat the catch as luck and this step as the method.

    NO `--since` (g-115-6959 / guard-4539), and this site is the one where it
    mattered most. `git log --since` is a TRAVERSAL CUTOFF, not a filter: git
    walks from the tip and STOPS at the first commit older than the cutoff, so
    ONE old-dated commit at the tip hides every recent commit behind it (measured
    on a fixture 2026-08-20: 7 commits 67 SECONDS old returned EMPTY). This probe
    exists PRECISELY to refute a false "the lane is idle" finding — so an empty
    result here re-authorizes the exact wrong conclusion the step was written to
    prevent, and the 2026-07-31 incident above would repeat with git itself as
    the false witness. Filter on the committer timestamp instead.
    NO count bound either, and that is measured, not lazy: this probe does not
    pass --no-merges, and the 14-day window holds 5613 commits (2026-08-20) — a
    --max-count=5000 draft DROPPED a real row here on its first run. The full
    --all walk without --name-only costs 0.156s against 18010 commits, so a bound
    buys nothing and can only reintroduce a silent miss. Widening to 60 days makes
    that worse, not better.
    """
    # NO --since and NO --max-count / -n: see the docstring ( /
    # guard-4539; the 5613-commit window). The window is applied below, on %ct.
    out = _run_text(runner, GIT_LOG)
    rows = []
    for line in out.splitlines():
        ct, _, rest = line.partition(" ")
        if not ct.isdigit():
            raise Unread("git log line without a committer timestamp: {!r}".format(line[:80]))
        if RESTRUCTURE_RE.search(rest):     # grep -iE on `cut -d' ' -f2-`
            rows.append((int(ct), rest))
    parts = []
    for days, secs in ((14, WINDOW_14D), (60, WINDOW_60D)):
        hits = [rest for ct, rest in rows if ct >= now - secs]   # awk '$1 >= c'
        head = "{} days: {} row{}".format(days, len(hits), "" if len(hits) == 1 else "s")
        if len(hits) > RESTRUCTURE_SHOWN:
            head += " (first {} shown)".format(RESTRUCTURE_SHOWN)
        parts.append(head)
        parts.extend(hits[:RESTRUCTURE_SHOWN])
        if hits:
            break
    return "\n".join(parts)


def growth_log(world_dir) -> str:
    """Phase 2.3: the skill's growth-log program, run in-process: the last 30
    `tree_growth_log` rows of <world>/knowledge/tree/_tree.yaml, as YAML."""
    import yaml
    if world_dir is None:
        raise Unread("WORLD_DIR unresolved")
    path = Path(world_dir) / 'knowledge' / 'tree' / '_tree.yaml'
    try:
        with open(str(path), 'r', encoding='utf-8') as f:
            tree = yaml.safe_load(f)
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise Unread("{}: {}".format(type(e).__name__, e))
    if not isinstance(tree, dict):
        raise Unread("{} is not a mapping".format(path))
    rows = tree.get('tree_growth_log') or []
    if not isinstance(rows, list):
        raise Unread("tree_growth_log is not a list")
    log = rows[-GROWTH_TAIL:]
    return "{} of {} rows\n{}".format(
        len(log), len(rows),
        yaml.dump(log, sort_keys=False, allow_unicode=True).rstrip("\n"))


def briefing(runner=_default_runner, now=None, meta_dir="", world_dir="") -> str:
    """The six readings of Phases 2.1-2.4, each under its own heading.

    meta_dir / world_dir default ("") to _paths' META_DIR / WORLD_DIR; tests
    pass fixture dirs and a runner.
    """
    import time
    if meta_dir == "" or world_dir == "":
        try:
            from _paths import META_DIR, WORLD_DIR
        except Exception:
            META_DIR = WORLD_DIR = None
        meta_dir = META_DIR if meta_dir == "" else meta_dir
        world_dir = WORLD_DIR if world_dir == "" else world_dir
    now = int(time.time()) if now is None else now
    tree_py = [sys.executable, str(SCRIPTS / "tree.py"), "read", "--stats", "--by-l1"]
    sections = [
        ("2.1 L1 skew (S1): l1-skew-check.sh --markdown", [
            ("skew", lambda: _run_text(
                runner, bash_cmd(SCRIPTS / "l1-skew-check.sh", "--markdown")))]),
        ("2.1 L1 stats (S1): tree.py read --stats --by-l1", [
            ("stats", lambda: _run_json_text(runner, tree_py))]),
        ("2.2 L1 pick rate (S9): last {} rows of l1-pick-log.jsonl".format(PICK_TAIL), [
            ("pick-rate", lambda: pick_rate(meta_dir))]),
        ("2.2b restructure commits: git log --all by committer time, 14 days, "
         "60 days when 14 has none", [
            ("restructure", lambda: restructure(runner, now))]),
        ("2.3 tree growth log: last {} rows".format(GROWTH_TAIL), [
            ("growth-log", lambda: growth_log(world_dir))]),
        ("2.4 emergence (S4, S6, S7): l1-emergence-detector.sh --markdown, then JSON", [
            ("emergence markdown", lambda: _run_text(
                runner, bash_cmd(SCRIPTS / "l1-emergence-detector.sh", "--markdown"))),
            ("emergence json", lambda: _run_json_text(
                runner, bash_cmd(SCRIPTS / "l1-emergence-detector.sh")))]),
    ]
    out = []
    for heading, readings in sections:
        out.append("## " + heading)
        for name, read in readings:
            try:
                out.append(read())
            except Unread as e:
                out.append("{}: not read ({})".format(name, e))
            except Exception as e:  # any other fault is a blind reading, never a quiet one
                out.append("{}: not read ({}: {})".format(name, type(e).__name__, e))
        out.append("")
    return "\n".join(out).rstrip("\n")


def selftest() -> int:
    quiet = {"skew": {"any_flagged": False},
             "emergence": {"s4_new_l1_candidates": [], "s6_cross_domain_leaks": [],
                           "s7_reparent_signals": {"status": "imbalanced", "findings": [
                               {"signal": "stable-reference"}]}},
             "stamp": {"timestamp": "2026-12-10T01:00:00",
                       "world_goals_count_at_last_fire": 9000},
             "growth_log": [{"op": "DECOMPOSE", "date": "2026-12-11"},
                            {"op": "L1_ADD", "date": "2026-04-04"}],
             "entry_count": 9000, "cadence": 200, "cap_pct": 40.0,
             "today": "2026-12-18", "world_count": 9210, "agent": "t"}
    r = decide(quiet)
    assert r["verdict"] == "no_change", r
    assert r["entry"].startswith("### 2026-12-18 -- world-count 9210"), r
    assert HEADING_RE.findall(r["entry"]) == [("2026-12-18", "9210")]
    assert "at 40.0% of the Read cap" in r["entry"], r
    r = decide(dict(quiet, cap_pct=69.88))  # just under the 70% trigger must not read as 70%
    assert r["verdict"] == "no_change" and "at 69.9% of the Read cap" in r["entry"], r
    cases = [
        ("skew", {"any_flagged": True}, "L1 skew flagged"),
        ("skew", None, "skew check unreadable"),
        ("emergence", dict(quiet["emergence"], s4_new_l1_candidates=[{}]), "S4 new-L1 candidate"),
        ("emergence", dict(quiet["emergence"], s7_reparent_signals={"status": "data_sparse"}), "S7 status data_sparse"),
        ("emergence", dict(quiet["emergence"], s7_reparent_signals={"status": "imbalanced", "findings": [{"signal": "hot"}]}), "S7 hot"),
        ("growth_log", [{"op": "L1_RENAME", "date": "2026-12-10"}], "L1 op since last fire"),
        ("entry_count", 8700, "lost window: last fire left no entry"),
        ("entry_count", None, "no world-count assessment heading"),
        ("cap_pct", 71.0, "assessments over 70% of cap"),
        ("stamp", None, "no team stamp"),
    ]
    for key, val, reason in cases:
        r = decide(dict(quiet, **{key: val}))
        assert r["verdict"] == "review" and reason in r["reasons"], (key, r)
        assert "entry" not in r
    print("fresh-eyes-tree-prepass selftest: OK ({} cases)".format(len(cases) + 1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="print inputs and verdict as JSON")
    mode.add_argument("--briefing", action="store_true",
                      help="print the six Phase 2.1-2.4 readings instead of the verdict")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.briefing:
        print(briefing())
        return 0
    inp = gather()
    out = decide(inp)
    if args.json:
        print(json.dumps({"inputs": {k: v for k, v in inp.items()
                                     if k not in ("growth_log", "emergence")},
                          **out}, indent=2, default=str))
    else:
        line = "PREPASS: " + out["verdict"]
        if out["reasons"]:
            line += " -- " + "; ".join(out["reasons"])
        print(line)
        if out.get("entry"):
            print(out["entry"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
