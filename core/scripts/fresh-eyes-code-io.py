#!/usr/bin/env python3
"""fresh-eyes-code-io.py — the three bookkeeping phases of /fresh-eyes-code.

Phase 1 (assemble the target set), Phase 5 (tag and post each finding) and
Phase 5b (record the reviewed set for the partner's cooldown) are reads, a
cap, a fixed tag rule and writes. They move here; the review itself (Phases 2
to 4.5: what counts as a finding, its severity and its text) stays with the
model.

  assemble (<path>... | --goal <goal-id> | --since <iso> [--author <agent>])
           [--snapshot-to <path>]
      Builds the raw list from one source:
        explicit paths   argv order; a path that does not exist goes to
                         `missing` and is dropped (world/ and meta/ resolve
                         through _paths, guard-132)
        --goal           experience-read.sh --goal: each record's
                         content_path, then repo paths its text names, in
                         record order; paths that do not exist go to `missing`
        --since          cross-agent-recent-changes.sh --since [--agent]: its
                         review-priority order, never re-sorted (g-115-11171)
      De-duplicates, keeps the FIRST 20 in that order (`target_files`) and
      reports the rest (`skipped_count`, `skipped`). With --snapshot-to and a
      non-empty set, writes the review-time content hashes there before any
      pass reads a file (g-115-11266), using _fresh_eyes_signatures.file_sig.
      An empty set is a result, not an error: Phase 4 records it.

  record --files-json <json list> --snapshot <path> [--agent <name>]
      Writes agent_status.<agent>.last_fresh_eyes_run {files, time, count,
      content_signatures} through team-state-update.sh. Signatures come from
      the Phase 1 snapshot only; a missing snapshot, or a file it lacks, gets
      the no-snapshot sentinel so the reader counts it not covered
      (g-115-15441). An empty list writes nothing. --agent defaults to
      $MIND_AGENT.

  publish --findings-file <json list> --source-tag <guard-343|g-248-07|g-248-08|user-invocation>
          [--author <reviewed agent>]
      Posts each finding (Phase 4.5's list, each object with the model's
      `body` added) through board-post.sh --channel findings --type finding,
      the body on stdin and the tags from tags_for (why each tag: its
      docstring). Prints one line per finding: `<finding_id> -> <msg-id>`,
      `<finding_id> FAILED (rc N: <reason>)`, or `<finding_id> NO-ID (...)`
      when the outcome is unknown, then `published N of M`. A failed post
      does not stop the rest. Nothing is posted when any finding cannot be
      tagged: each is named `REFUSED (<why>)` and the run exits 2, since an
      untagged or wrongly tagged post routes to nobody in silence
      (g-115-5265).

Exit: 0 ok; 1 a read, the team-state write or a post failed (`failures` or
the FAILED / NO-ID lines say which; the record step is fail-open for the
review, the board post is the record); 2 usage, or a finding refused.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580
from _fresh_eyes_signatures import NO_SNAPSHOT, file_sig  # noqa: E402  the one signature algorithm

CAP = 20
PATH_RE = re.compile(r"(?<![\w/.-])((?:core|\.claude|mind_api|world|meta)/[\w./-]*\w\.(?:py|sh|md|yaml|yml|json|jsonl|txt))")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> through bash, from the project root."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv], input=stdin,
        capture_output=True, text=True, timeout=300, cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _resolve(rel):
    if rel.startswith(("world/", "meta/")):
        try:
            import _paths
            return Path(_paths.resolve_file_path(rel))
        except Exception:  # noqa: BLE001 — an unconfigured dir reads as missing
            return None
    p = Path(rel)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _exists(rel):
    full = _resolve(rel)
    return bool(full) and full.is_file()


def _dedupe(seq):
    out = []
    for p in seq:
        p = p.strip()
        if p and p not in out:
            out.append(p)
    return out


def _sig(rel):
    return file_sig(rel, str(PROJECT_ROOT))


def raw_from_goal(goal_id, failures):
    rc, out, err = _run("experience-read.sh", "--goal", goal_id)
    try:
        recs = json.loads(out) if rc == 0 and out.strip() else None
    except ValueError:
        recs = None
    if recs is None:
        failures.append(f"experience-read.sh --goal {goal_id} failed (rc {rc}): {(err or out or '').strip()[:200]}")
        return []
    if isinstance(recs, dict):
        recs = [recs]
    raw = []
    for r in recs if isinstance(recs, list) else []:
        if not isinstance(r, dict):
            continue
        if r.get("content_path"):
            raw.append(str(r["content_path"]))
        raw.extend(PATH_RE.findall(json.dumps({k: v for k, v in r.items() if k != "content_path"})))
    return raw


def raw_from_since(since, author, failures):
    argv = ["--since", since] + (["--agent", author] if author else [])
    rc, out, err = _run("cross-agent-recent-changes.sh", *argv)
    if rc != 0:
        failures.append(f"cross-agent-recent-changes.sh failed (rc {rc}): {(err or out or '').strip()[:200]}")
        return []
    return out.splitlines()


def assemble(paths=(), goal=None, since=None, author=None, snapshot_to=None):
    res = {"failures": [], "missing": []}
    if paths:
        res["source"], raw, check = "paths", list(paths), True
    elif goal:
        res["source"], raw, check = "goal", raw_from_goal(goal, res["failures"]), True
    else:
        res["source"], raw, check = "since", raw_from_since(since, author, res["failures"]), False
    raw = _dedupe(raw)
    if check:
        res["missing"] = [p for p in raw if not _exists(p)]
        raw = [p for p in raw if p not in res["missing"]]
    res["target_files"] = raw[:CAP]
    res["skipped"] = raw[CAP:]
    res["skipped_count"] = len(res["skipped"])
    res["snapshot"] = None
    if snapshot_to and res["target_files"]:
        sigs = {p: s for p in res["target_files"] if (s := _sig(p)) is not None}
        Path(snapshot_to).parent.mkdir(parents=True, exist_ok=True)
        staging = snapshot_to + ".tmp"
        with open(staging, "w", encoding="utf-8") as fh:
            json.dump(sigs, fh)
        os.replace(staging, snapshot_to)
        res["snapshot"] = snapshot_to
        res["signed"] = len(sigs)
    return res


def snapshot_sigs(files, snapshot):
    try:
        with open(snapshot, encoding="utf-8") as fh:
            stored = json.load(fh)
        if not isinstance(stored, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError, TypeError) as exc:
        return {p: NO_SNAPSHOT for p in files}, f"no usable snapshot at {snapshot} ({exc})"
    return {p: stored.get(p, NO_SNAPSHOT) for p in files}, None


def record(files, snapshot, agent, now=None):
    res = {"failures": [], "notes": []}
    files = _dedupe([f for f in files if isinstance(f, str)])[:CAP]
    if not files:
        res["written"] = False
        res["notes"].append("no target files: nothing recorded")
        return res
    if not agent:
        res["failures"].append("no agent: pass --agent or set MIND_AGENT")
        return res
    sigs, warn = snapshot_sigs(files, snapshot)
    if warn:
        res["notes"].append(warn + "; recording the no-snapshot sentinel, so a later edit is not read as covered")
    value = {"files": files, "time": now or datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
             "count": len(files), "content_signatures": sigs}
    rc, out, err = _run("team-state-update.sh", "--field", f"agent_status.{agent}.last_fresh_eyes_run",
                        "--value", json.dumps(value), "--operation", "set")
    res["value"] = value
    res["written"] = rc == 0
    if rc != 0:
        res["failures"].append(f"team-state-update.sh failed (rc {rc}): {(err or out or '').strip()[:200]}")
    return res


SOURCE_TAGS = ("guard-343", "g-248-07", "g-248-08", "user-invocation")
TRIGGER_SEVERITIES = ("invalidates", "constrains")


def tags_for(finding, source_tag, reviewed_agent=None):
    r"""The --tags string for one finding: Phase 5's three shapes, word for word.

      invalidates|constrains  insight_trigger,{route_tag}severity:{severity},affects:{file},fresh-eyes-code,{source_tag}
                              route_tag = "requires_action_by:{reviewed_agent}," when --author was passed, else ""
      enables                 enables,fresh-eyes-code,{source_tag}
      anything else           informs,fresh-eyes-code,{source_tag}   (informs, the zero-finding case, and any
                              other severity value: the skill's old ELSE branch posted them all this way)

    `source_tag` = `guard-343` (shape α), `g-248-07` or `g-248-08` (shape β),
    `user-invocation` (shape γ). Lets downstream auditors filter by trigger source.
    Raises ValueError for a finding it cannot tag (refuse_reason says why).

    Moved from SKILL.md Phase 5, word for word:

    Route via insight-trigger infrastructure (consumes via insight-trigger-gate.py).

    `requires_action_by:` is LOAD-BEARING, not decoration. insight-trigger-gate.py
    `_collect_triggers` SKIPS any trigger whose requires_action_by is absent, by
    documented policy ("if requires_action_by is absent, BOTH agents see it and
    neither is required to act — skip to avoid duplicate work"). This skill omitted
    the tag, so its own findings were unroutable by the consumer its own Phase 5
    names. Measured 2026-08-07 (alpha, uname -r 6.8.0-136-generic)
    over the live findings channel, 5282 records: 1139 fresh-eyes-code posts, 496
    carrying invalidates|constrains, and only 15 carrying requires_action_by: —
    so 481 actionable findings were dropped in silence. Counterfactual on a real
    post (msg-20260807-195917-alpha-5270): identical tags + requires_action_by:
    → routes.

    `affects:<file-path>` is NOT the blocker, contrary to what g-115-5265 was filed
    claiming: the gate parses affects: with a generic prefix parser and extracted
    the file path fine. (The sibling insight-trigger-sweep.py DOES require
    affects:g-NNN-NN, but it drops these posts one clause earlier anyway — it needs
    requires_action_by: AND action_type:, and neither is emitted here. See the
    "Two consumers, two contracts" note below.)

    α (own post-state-update files) and γ (user-directed): the author IS the
    actor and is already present. The gate skips self-triggers by design
    (`author == self_agent` → continue), so an address here would route to
    nobody. Deliberately unaddressed — this is the "separated, recorded" half.

    Two consumers, two contracts — know which one you are writing for (g-115-5265)

    `insight_trigger` posts are read by two scripts with **deliberately different**
    predicates. A finding that satisfies one is not thereby routed by the other, and
    neither reports what it declined to admit — so a post that reaches nobody looks
    exactly like a post with nothing to route.

    | | `insight-trigger-gate.py` | `insight-trigger-sweep.py` |
    |---|---|---|
    | role | immediate, narrow severity | periodic, broader severity, idempotent |
    | requires | `insight_trigger` + `requires_action_by:` + severity ∈ {invalidates, constrains} | `requires_action_by:` **and** `action_type:` |
    | skips self-triggers | yes (`author == self_agent`) | no |
    | parses `affects:` as | any string (generic prefix parser) | `^affects:(g-\d+-\d+)$` only |

    **This skill writes for the GATE.** It emits no `action_type:`, so the sweep will
    never admit its posts — that is intended, not a second bug to fix: the sweep is for
    explicitly-addressed agent-to-agent routing, and a code-review finding is not that.

    Consequences worth carrying:

    - The gate is the reason `requires_action_by:` is mandatory above. It is also why
      addressing a finding to yourself accomplishes nothing.
    - An `affects:<file-path>` value survives the gate but has no goal to probe, so
      `_act_on_trigger` files the Investigate goal with an
      `affects target not found in any queue` warning. That is a **degraded**, not
      broken, path. Emitting `affects:<goal-id>` instead — when the finding is
      attributable to a specific goal — upgrades it to a real target-status re-probe
      and suppresses the warning. Prefer the goal-id form when a goal is known.
    - Do not "fix" the gap by widening the sweep's `AFFECTS_RE` to accept file paths.
      That widens a matcher over a live corpus (guard-2201) whose fresh-eyes-code
      population is ~1,100 posts, and it would not route a single additional finding,
      because those posts fail the `action_type:` clause first. Measured, not assumed.

    Pinned by `core/scripts/tests/test_fresh_eyes_code_trigger_contract.py`, which
    feeds this function's tag shape through the gate's own `_collect_triggers` and
    carries a positive control proving the pre-fix shape was dropped.
    """
    why = refuse_reason(finding, source_tag, reviewed_agent)
    if why:
        raise ValueError(why)
    severity = finding.get("severity")
    if severity in TRIGGER_SEVERITIES:
        route_tag = f"requires_action_by:{reviewed_agent}," if reviewed_agent else ""
        return (f"insight_trigger,{route_tag}severity:{severity},"
                f"affects:{finding['file']},fresh-eyes-code,{source_tag}")
    if severity == "enables":
        return f"enables,fresh-eyes-code,{source_tag}"
    return f"informs,fresh-eyes-code,{source_tag}"


def refuse_reason(finding, source_tag, reviewed_agent=None):
    """Why this finding cannot be tagged and posted, or None when it can."""
    if not isinstance(finding, dict):
        return "not a JSON object"
    if source_tag not in SOURCE_TAGS:
        return f"source tag {source_tag!r} is not one of {', '.join(SOURCE_TAGS)}"
    if reviewed_agent is not None and (not reviewed_agent or "," in reviewed_agent):
        return f"reviewed agent {reviewed_agent!r} cannot be a tag value"
    for key in ("finding_id", "body"):
        if not isinstance(finding.get(key), str) or not finding[key].strip():
            return f"no {key}"
    severity = finding.get("severity")
    if severity in TRIGGER_SEVERITIES:
        f = finding.get("file")
        if not isinstance(f, str) or not f.strip():
            return f"severity {severity} needs a file for its affects: tag"
        if "," in f:
            return f"file {f!r} holds a comma, which would split its affects: tag"
    return None


def _name(finding, i):
    fid = finding.get("finding_id") if isinstance(finding, dict) else None
    return fid.strip() if isinstance(fid, str) and fid.strip() else f"finding[{i}]"


def _reason(out, err):
    lines = [ln.strip() for ln in (err or "").splitlines() if ln.strip()]
    real = [ln for ln in lines if not ln.startswith("[board-post] WARN")]
    pick = (real or lines or [ln.strip() for ln in (out or "").splitlines() if ln.strip()] or ["no output"])[0]
    return pick[:200]


def publish(findings, source_tag, reviewed_agent=None):
    """Tag and post each finding. Returns (lines, exit code); see the module docstring."""
    if not findings:
        return ["no findings: Phase 4 always emits at least one, so nothing was posted"], 2
    tagged, refused = [], []
    for i, f in enumerate(findings):
        why = refuse_reason(f, source_tag, reviewed_agent)
        if why:
            refused.append(f"{_name(f, i)} REFUSED ({why})")
        else:
            tagged.append((f, tags_for(f, source_tag, reviewed_agent)))
    if refused:
        return refused + [f"nothing posted: {len(refused)} of {len(findings)} findings cannot be tagged"], 2
    lines, landed = [], 0
    for f, tags in tagged:
        fid = f["finding_id"].strip()
        try:
            rc, out, err = _run("board-post.sh", "--channel", "findings", "--type", "finding",
                                "--tags", tags, stdin=f["body"])
        except subprocess.TimeoutExpired:
            lines.append(f"{fid} NO-ID (board-post.sh timed out; check the board before re-posting)")
            continue
        except OSError as exc:
            lines.append(f"{fid} FAILED (board-post.sh could not run: {exc})")
            continue
        msg_id = next((ln.strip() for ln in reversed((out or "").splitlines()) if ln.strip()), "")
        if rc != 0:
            lines.append(f"{fid} FAILED (rc {rc}: {_reason(out, err)})")
        elif not msg_id:
            lines.append(f"{fid} NO-ID (rc 0 but no message id printed; check the board before re-posting)")
        else:
            lines.append(f"{fid} -> {msg_id}")
            landed += 1
    lines.append(f"published {landed} of {len(tagged)}")
    return lines, 0 if landed == len(tagged) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fresh-eyes-code-io")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("assemble")
    a.add_argument("paths", nargs="*")
    a.add_argument("--goal")
    a.add_argument("--since")
    a.add_argument("--author")
    a.add_argument("--snapshot-to")
    r = sub.add_parser("record")
    r.add_argument("--files-json", required=True)
    r.add_argument("--snapshot", required=True)
    r.add_argument("--agent", default=os.environ.get("MIND_AGENT"))
    p = sub.add_parser("publish")
    p.add_argument("--findings-file", required=True)
    p.add_argument("--source-tag", required=True, choices=SOURCE_TAGS)
    p.add_argument("--author")
    args = ap.parse_args(argv)
    if args.cmd == "publish":
        try:
            with open(args.findings_file, encoding="utf-8") as fh:
                findings = json.load(fh)
        except (OSError, ValueError) as exc:
            ap.error(f"--findings-file unreadable: {exc}")
        if not isinstance(findings, list):
            ap.error("--findings-file must hold a JSON list of findings")
        lines, code = publish(findings, args.source_tag, args.author)
        print("\n".join(lines))
        return code
    if args.cmd == "assemble":
        sources = sum(bool(x) for x in (args.paths, args.goal, args.since))
        if sources != 1:
            ap.error("give exactly one of: paths, --goal, --since")
        if args.author and not args.since:
            ap.error("--author goes with --since")
        res = assemble(args.paths, args.goal, args.since, args.author, args.snapshot_to)
    else:
        try:
            files = json.loads(args.files_json)
        except ValueError:
            ap.error("--files-json is not JSON")
        if not isinstance(files, list):
            ap.error("--files-json must be a JSON list")
        res = record(files, args.snapshot, args.agent)
    print(json.dumps(res, indent=2))
    return 1 if res["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
