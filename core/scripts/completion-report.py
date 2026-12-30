#!/usr/bin/env python3
"""completion-report.py -- the completion report's window, gather and close steps in one call each.

  window [--agent A] [--since ISO] [--json]
      Phase 1: resolve `since` (first match wins: --since, the last-report-timestamp
      stamp, handoff.yaml session_start, else none = Lifetime) and print it with
      read_start, the moment the report began reading. read_start is the value
      Phase 5 stamps (guard-7460), so it is taken here, before any data is read.

  close --since <ISO|lifetime> --read-start ISO [--agent A] [--notes-file F]
        [--allow-duplicate '<what is new>'] [--dry-run]
      Phases 5 and 5.5, in the one safe order: build both digest twins with an
      EXPLICIT --since, THEN write the stamp, THEN send through notify-user.sh
      --category user-digest. The digest never re-reads a stamp written moments
      earlier, which is how a 0h "Done: 0 goals" digest went out (2026-09-02).
      For `lifetime` it passes read_start - 48h, the digest's own default window.
      The stamp is written even when the build fails, so the report's freshness
      marker never goes stale behind a broken builder.

  gather --since <ISO|lifetime> [--agent A] [--out-dir DIR]
      Phase 2's eighteen reads, in the skill's order, each through the wrapper and
      arguments its step names, with its own timeout (gather() below). It skips steps
      1, 4 and 13 for `lifetime`, runs 12's delta only when outcome-metrics.yaml exists
      (--prior only when the snapshot does, --since only when since is set), and
      feeds 12's --goals-completed and 13's goal ids from step 1, only when step 1
      read cleanly. Every step's stdout and stderr are kept whole: inline up to
      INLINE_MAX bytes, otherwise in a file under DIR (default
      agents/<agent>/temp/scratch/$MIND_SID/), in a new completion-gather-* folder
      per run. A step that exits non-zero, times out, is not reached inside BUDGET_S
      or prints non-JSON where its step reads JSON is `failed` with its rc and
      stderr, never an empty value; the other steps still run. The printed index
      is also written to <run folder>/index.json, which completion-contribution.sh
      --gather reads (a failed write adds index_error and changes nothing else).

Exit: window 0; close 0 when it ran (notify_rc says what happened); gather 0 when
every step it ran is ok, 1 when any failed; 2 usage.
What stays with the model: the notes file, whether an rc-4 duplicate adds
something new (re-run with --allow-duplicate), the rc-5 fallback goal, and every
reading of a gathered step.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import body_manners  # noqa: E402  (body_present: is this a Mind with a body, )
from _paths import PROJECT_ROOT, WORLD_DIR, agent_dir  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

CATEGORY = "user-digest"  # ALWAYS_SEND; never `completion`, which the routing gate suppresses
WAIVER = ("deterministic store-derived digest (completion-digest.sh); goal titles and question text "
          "are quoted verbatim from the records, whose claims were gated when filed")
MEANING = {
    0: "sent",
    2: "usage or build error",
    3: "suppressed by routing (re-routed to the board)",
    4: "duplicate: a digest already went out inside the 20h window",
    5: "no transport configured: file the fallback goal",
    6: "transport failed",
    7: "refused by the data-class gate",
    8: "refused by the recipient gate",
    9: "refused by the approval-request gate",
}
NOTICE_TITLE = "User Notice: Fleet digest available"  # the rc-5 fallback goal, as the skill's Phase 5.5 titles it
OPEN_STATUSES = ("candidate", "pending", "in-progress", "blocked")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).strip()[:19])
    except Exception:
        return None


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(bash_cmd(Path(PROJECT_ROOT) / "core" / "scripts" / script, *args),
                          capture_output=True, text=True, timeout=600)


def _session(agent: str) -> Path:
    return agent_dir(agent) / "session"


def _handoff_session_start(path: Path):
    if not path.exists():
        return None
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return _ts(data.get("session_start")) if isinstance(data, dict) else None
    except Exception:
        return None


def window(agent: str, since_arg: str = "", now: datetime | None = None, session: Path | None = None) -> dict:
    now = now or _now()
    session = session or _session(agent)
    since, source = None, "none"
    if since_arg:
        since, source = _ts(since_arg), "arg"
        if since is None:
            raise ValueError(f"--since is not an ISO timestamp: {since_arg!r}")
    if since is None:
        stamp = session / "last-report-timestamp"
        if stamp.exists():
            since = _ts(stamp.read_text(encoding="utf-8", errors="replace"))
            source = "last-report-timestamp" if since else "none"
    if since is None:
        since = _handoff_session_start(session / "handoff.yaml")
        source = "handoff.session_start" if since else "none"
    out = {"since": since.isoformat() if since else None, "since_source": source,
           "label": "delta" if since else "Lifetime", "read_start": now.isoformat(),
           "hours": round((now - since).total_seconds() / 3600, 1) if since else None}
    return out


def _open_notice(run) -> str:
    """The fallback goal of an earlier report while it is open: the duplicate gate refuses a second one."""
    try:
        rows = json.loads(run("aspirations-query.sh", "--title-contains", NOTICE_TITLE).stdout)
        return next((r["goal_id"] for r in rows if r.get("status") in OPEN_STATUSES), "")
    except Exception:  # an unread queue is not an open notice: the report asks for the goal, as before
        return ""


def close(agent: str, since: str, read_start: str, notes_file: str = "", allow_duplicate: str = "",
          dry_run: bool = False, run=_run, session: Path | None = None, today: str | None = None) -> dict:
    session = session or _session(agent)
    rs = _ts(read_start)
    if rs is None:
        raise ValueError(f"--read-start is not an ISO timestamp: {read_start!r}")
    if since == "lifetime":
        since_passed = (rs - timedelta(hours=48)).isoformat()
    elif _ts(since) is None:
        raise ValueError(f"--since must be an ISO timestamp or 'lifetime': {since!r}")
    else:
        since_passed = _ts(since).isoformat()
    md, html = session / "fleet-digest.md", session / "fleet-digest.html"
    rel = _rel
    dargs = ["--agent", agent, "--since", since_passed]
    if notes_file:
        dargs += ["--notes-file", notes_file]
    dargs += ["--out", rel(md), "--html-out", rel(html)]
    built = run("completion-digest.sh", *dargs)
    html_ok = html.exists() and html.read_text(encoding="utf-8", errors="replace")[:200].lstrip().lower().startswith(("<html", "<!doctype html"))
    digest = {"rc": built.returncode, "since_passed": since_passed, "md": rel(md),
              "md_bytes": md.stat().st_size if md.exists() else 0, "html_ok": html_ok}
    if built.returncode:
        digest["error"] = (built.stderr or built.stdout or "").strip()[-300:]
    stamp_written = False
    try:
        (session / "last-report-timestamp").write_text(rs.isoformat() + "\n", encoding="utf-8")
        stamp_written = True
    except OSError as e:
        digest["stamp_error"] = str(e)
    out = {"digest": digest, "stamp_written": stamp_written}
    if built.returncode or not md.exists():
        out.update(notify_rc=None, meaning="not sent: the digest did not build", fallback_needed=False)
        return out
    nargs = ["--agent", agent, "--category", CATEGORY,
             "--subject", f"Fleet digest — {today or _now().date().isoformat()}",
             "--message-file", rel(md)]
    if html_ok:
        nargs += ["--builder-arg=--html-file", f"--builder-arg={rel(html)}"]
    nargs += ["--builder-arg=--disproof-waived", f"--builder-arg={WAIVER}"]
    if allow_duplicate:
        nargs += ["--allow-duplicate", allow_duplicate]
    if dry_run:
        nargs.append("--dry-run")
    sent = run("notify-user.sh", *nargs)
    no_file = ""
    if sent.returncode == 5:
        if body_manners.body_present():  # a home: nobody there reads a goal as a notice ()
            no_file = f"no transport configured, and in a home no goal stands in for it: file none; the report is {rel(md)}"
        elif notice := _open_notice(run):
            no_file = f"no transport configured: the fallback goal {notice} is still open, so file none"
    out.update(notify_rc=sent.returncode, meaning=no_file or MEANING.get(sent.returncode, "unknown exit code"),
               fallback_needed=sent.returncode == 5 and not no_file)
    if sent.returncode not in (0, 4):
        out["notify_tail"] = (sent.stderr or sent.stdout or "").strip()[-300:]
    return out


# ---- gather: Phase 2's eighteen reads in one call ----------------------------------------------
# The skill's call sets the Bash timeout to 600000 ms (the tool's maximum); BUDGET_S stops starting
# reads 60 s before that, so the index always prints before the tool would kill the call.
BUDGET_S = 540
STEP_TIMEOUT_S = 120  # each read was its own Bash call, which had the tool's 120 s default
# goal-selector.sh blocked has measured 41-136 s on fleet boxes and has hit a 120 s timeout;
# recurring-hit-rates.sh reads each goal with its own 60 s query. Both get more room.
SLOW_TIMEOUT_S = 240
INLINE_MAX = 4096  # an output at or under this many bytes is printed in the index; larger goes to a file


def _rel(p) -> str:
    return os.path.relpath(p, PROJECT_ROOT) if str(p).startswith(str(PROJECT_ROOT)) else str(p)


def _text(v) -> str:
    if v is None:
        return ""
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


def _run_step(script: str, args: list, timeout: int, env: dict) -> tuple:
    """(rc, stdout, stderr); rc is "timeout" when the read ran past its timeout. The read runs in its
    own process group, so a timeout kills a wrapper's child too and never hangs on its pipes."""
    path = Path(PROJECT_ROOT) / "core" / "scripts" / script
    argv = [sys.executable, str(path), *args] if script.endswith(".py") else bash_cmd(path, *args)
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(PROJECT_ROOT),
                         env=env, encoding="utf-8", errors="replace", start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            if hasattr(os, "killpg"):
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
            out, err = p.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            out, err = "", ""
        return "timeout", _text(out), _text(err) + f"\n[gather] killed after its {timeout} s timeout"


def _scratch(agent: str) -> Path:
    sid = (os.environ.get("MIND_SID") or "").strip()
    if not sid:
        raise ValueError("no --out-dir and no $MIND_SID: give --out-dir for the gathered outputs")
    return agent_dir(agent) / "temp" / "scratch" / sid


def _keep(entry: dict, name: str, text: str, run_dir: Path, key: str, parsed=None, parsed_ok=False) -> None:
    """Keep one stream whole: inline up to INLINE_MAX bytes, else in run_dir/<key>.<name>."""
    size = len(text.encode("utf-8"))
    entry[name + "_bytes"] = size
    if size <= INLINE_MAX:
        if text or name == "out":
            entry[name] = parsed if parsed_ok else text
        return
    path = run_dir / f"{key}.{name}"
    try:
        path.write_text(text, encoding="utf-8")
        entry[name + "_file"] = _rel(path)
    except OSError as e:  # never lose a read: print it whole instead
        entry[name] = text
        entry[name + "_file_error"] = str(e)


def gather(agent: str, since: str, out_dir=None, run=None, session: Path | None = None,
           world_dir=None, clock=time.monotonic, budget: int = BUDGET_S) -> dict:
    lifetime = since == "lifetime"
    if not lifetime and _ts(since) is None:
        raise ValueError(f"--since must be an ISO timestamp or 'lifetime': {since!r}")
    run = run or _run_step
    session = session or _session(agent)
    world_dir = WORLD_DIR if world_dir is None else world_dir
    base = Path(out_dir) if out_dir else _scratch(agent)
    try:
        base.mkdir(parents=True, exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(prefix=f"completion-gather-{_now():%Y%m%dT%H%M%S}-", dir=str(base)))
    except OSError as e:
        raise ValueError(f"cannot make a folder for the gathered outputs under {base}: {e}")
    env = {**os.environ, "MIND_AGENT": agent, "MIND_AGENT": agent}
    s_args = [] if lifetime else ["--since", since]
    start, steps = clock(), {}

    def skip(key, cmd, reason):
        steps[key] = {"cmd": cmd, "status": "skipped", "reason": reason}

    def do(key, script, args, reads_json=False, timeout=STEP_TIMEOUT_S):
        shown = ("python3 " if script.endswith(".py") else "bash ") + "core/scripts/" + script
        cmd = shlex.join([*shown.split(" "), *args])
        left = budget - (clock() - start)
        if left < 1:
            steps[key] = {"cmd": cmd, "status": "failed", "rc": "not run",
                          "err": f"the gather's {budget} s budget was spent before this read; run its own Bash: line"}
            return None
        t = min(timeout, int(left))
        t0 = clock()
        try:
            rc, out, err = run(script, list(args), t, env)
        except OSError as e:
            rc, out, err = "error", "", f"[gather] could not start the read: {e}"
        out, err = _text(out), _text(err)
        entry = {"cmd": cmd, "status": "ok" if rc == 0 else "failed", "rc": rc, "timeout_s": t,
                 "seconds": round(clock() - t0, 1)}
        try:
            parsed, parsed_ok = json.loads(out), True
        except ValueError as e:
            parsed, parsed_ok = None, False
            if reads_json and rc == 0:
                entry["status"] = "failed"
                entry["parse_error"] = f"stdout is not JSON, which this step reads: {e}"
        _keep(entry, "out", out, run_dir, key, parsed, parsed_ok)
        _keep(entry, "err", err, run_dir, key)
        steps[key] = entry
        return parsed if entry["status"] == "ok" and parsed_ok else None

    if lifetime:
        skip("1_completions", "bash core/scripts/recent-completions-packet.sh --journal --include-recurring",
             "lifetime: no window, so steps 1, 3b and 3c are skipped")
        p1 = None
    else:
        p1 = do("1_completions", "recent-completions-packet.sh",
                ["--journal", "--include-recurring", "--since", since], True)
    do("2_aspirations", "aspiration-window.sh", s_args, True)
    do("3_active_aspirations", "aspirations-read.sh", ["--summary"])
    if lifetime:
        skip("4_hypotheses", "bash core/scripts/pipeline-read.sh --resolved-since",
             "lifetime: step 5 gives the lifetime figures")
    else:
        do("4_hypotheses", "pipeline-read.sh", ["--resolved-since", since], True)
    do("5_accuracy", "pipeline-read.sh", ["--accuracy"])
    do("6_tree", "tree-read.sh", ["--stats"])
    # Moved word for word from agent-completion-report/SKILL.md Phase 2 step 7:
    # WAS `--summary` + "Count lines from each" until 2026-08-29 ():
    # 2,106,400 bytes loaded at EVERY /stop to produce three integers, two of
    # them WRONG. Counting summary LINES is not a record count, and it errs in
    # BOTH directions at once — which is why it read as a small single-store
    # defect for ten days instead of a defect in all three:
    #   +N  a field carrying an embedded newline emits a continuation line
    #       (3 guardrails today; `rule[:80]` in reasoning_bank.py truncates
    #       but does not strip \n — corroborated by guardrail-manifest.sh
    #       --stats, which independently reports "3 wrapped-text ... folded")
    #   -1  NONE of the three outputs ends with a trailing newline, and
    #       `wc -l` counts NEWLINES — so every store undercounts by 1
    # Measured 2026-08-29 (alpha): guardrails 5194 real lines / 5191
    # records, where wc -l said 5193 because the two errors partially
    # cancelled; reasoning-bank and pattern-signatures were BOTH off by -1,
    # though the goal that filed this had recorded them as delta 0.
    # Do NOT reintroduce a line count. --summary still exists if the CONTENT
    # is ever genuinely needed; this section has never needed it.
    for key, script in (("7_guardrails", "guardrails-read.sh"), ("7_reasoning_bank", "reasoning-bank-read.sh"),
                        ("7_pattern_signatures", "pattern-signatures-read.sh")):
        do(key, script, ["--count"], True)
    do("8_pending_questions", "pending-questions-read.sh", ["--status", "pending"], True)
    do("8_user_goals", "recent-completions-packet.sh", ["--user-goals", *s_args], True)
    do("9_blocked", "goal-selector.sh", ["blocked"], True, SLOW_TIMEOUT_S)
    do("10_board", "board-window.sh", s_args, True)
    do("11_health", "system-health-metrics.sh", [], True)

    p1_ok = isinstance(p1, dict) and isinstance(p1.get("goals_completed"), list) \
        and isinstance(p1.get("by_aspiration"), list)
    why_no_p1 = ("lifetime" if lifetime else
                 f"step 1 is {steps['1_completions']['status']} (rc {steps['1_completions'].get('rc')})"
                 if steps["1_completions"]["status"] != "ok" else
                 "step 1's packet has no goals_completed and by_aspiration lists")
    live = Path(world_dir) / "outcome-metrics.yaml" if world_dir else None
    exists = bool(live and live.is_file())
    steps["12_outcome_metrics"] = {"cmd": 'test -f "$WORLD_DIR/outcome-metrics.yaml"', "status": "ok", "rc": 0,
                                   "out": "exists" if exists else "absent"}
    if not world_dir:
        steps["12_outcome_metrics"]["err"] = "WORLD_DIR is not set; read as absent, as the bash test reads it"
    if exists:
        args = ["--now", str(live)]
        snapshot = session / "last-outcome-snapshot.yaml"
        if snapshot.is_file():
            args += ["--prior", _rel(snapshot)]
        args += s_args
        if p1_ok:
            args += ["--goals-completed", str(len(p1["goals_completed"]))]
        do("12_outcome_delta", "outcome_source_delta.py", args, True)
        if not p1_ok:
            steps["12_outcome_delta"]["note"] = f"--goals-completed left out ({why_no_p1}): divergence is null, not 0"
    else:
        skip("12_outcome_delta", "python3 core/scripts/outcome_source_delta.py",
             "no outcome-metrics.yaml: outcome_delta_available = false")
    if p1_ok:
        ids = []
        for group in p1["by_aspiration"]:
            for g in (group.get("goals") or []) if isinstance(group, dict) else []:
                if isinstance(g, dict) and g.get("recurring") and g.get("id") and g["id"] not in ids:
                    ids.append(g["id"])
        do("13_recurring_hits", "recurring-hit-rates.sh", ids, True, SLOW_TIMEOUT_S)
    else:
        skip("13_recurring_hits", "bash core/scripts/recurring-hit-rates.sh",
             f"no window goal ids ({why_no_p1}); the step's fail-open applies")
    do("14_grant_uses", "grant-use.sh", ["report", *s_args])

    index = {"since": since, "dir": _rel(run_dir), "budget_s": budget, "elapsed_s": round(clock() - start, 1),
             "failed": [k for k, v in steps.items() if v["status"] == "failed"],
             "skipped": [k for k, v in steps.items() if v["status"] == "skipped"],
             "stderr": [k for k, v in steps.items() if v.get("err") or v.get("err_file")],
             "steps": steps}
    try:  # completion-contribution.sh --gather reads it; a failed write changes nothing else
        (run_dir / "index.json").write_text(json.dumps(index), encoding="utf-8")
    except (OSError, TypeError, ValueError) as e:
        index["index_error"] = f"index.json not written: {e}"
    return index


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    agent_default = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    w = sub.add_parser("window")
    w.add_argument("--agent", default=agent_default)
    w.add_argument("--since", default="")
    w.add_argument("--json", action="store_true")
    c = sub.add_parser("close")
    c.add_argument("--agent", default=agent_default)
    c.add_argument("--since", required=True)
    c.add_argument("--read-start", required=True)
    c.add_argument("--notes-file", default="")
    c.add_argument("--allow-duplicate", default="")
    c.add_argument("--dry-run", action="store_true")
    g = sub.add_parser("gather")
    g.add_argument("--agent", default=agent_default)
    g.add_argument("--since", required=True)
    g.add_argument("--out-dir", default="")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    if not args.cmd or not args.agent:
        print("completion-report: a subcommand and an agent (--agent or MIND_AGENT) are required", file=sys.stderr)
        return 2
    try:
        if args.cmd == "window":
            out = window(args.agent, args.since)
            if not args.json:
                span = f"since {out['since']} ({out['since_source']}, {out['hours']}h)" if out["since"] else "Lifetime"
                print(f"▸ report window: {span}; read_start {out['read_start']} (Phase 5 stamps this)")
        elif args.cmd == "gather":
            out = gather(args.agent, args.since, args.out_dir or None)
            print(f"▸ gather: {len(out['steps'])} reads in {out['elapsed_s']} s; failed {out['failed'] or 'none'}; "
                  f"skipped {out['skipped'] or 'none'}; stderr on {out['stderr'] or 'none'}; "
                  f"outputs over {INLINE_MAX} bytes are in {out['dir']}")
            print(json.dumps(out))
            return 1 if out["failed"] else 0
        else:
            out = close(args.agent, args.since, args.read_start, args.notes_file, args.allow_duplicate, args.dry_run)
            print(f"▸ digest rc={out['digest']['rc']} stamp_written={out['stamp_written']} "
                  f"notify_rc={out['notify_rc']} ({out['meaning']})")
    except ValueError as e:
        print(f"completion-report: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
