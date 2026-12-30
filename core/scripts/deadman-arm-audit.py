#!/usr/bin/env python3
"""Stage-3 measurement: audit deadman-switch ARM COMPLIANCE per agent.

Companion to the arm-fix in `core/scripts/iteration-close.sh` /
`core/scripts/recurring-close.sh` (deadman-ON branch) and
`core/config/rationale/deadman-switch.md`. Scans each agent's Claude Code
transcript and classifies every deadman arm by RESPONSE FORM:

  batched  : the arm's own response (same message.id) ALSO contains
             Skill(aspirations) — the ideal atomic arm + immediate re-entry.
  followed : the arm's response has no Skill, but a LATER response emits
             Skill(aspirations) within FOLLOW_WINDOW_S — the SPLIT form
             (ScheduleWakeup ends the turn, its tool_result feeds back, a new
             response emits the Skill). SAFE: the 600s net is armed AND the
             loop re-enters; NEITHER response is a text-death.
  orphan   : NO Skill(aspirations) within FOLLOW_WINDOW_S after the arm — the
             only concerning form (the net is still armed, so a real death
             would still resurrect, but the loop did not visibly re-enter
             in-window — worth investigating).
  rearm    : the FIRST tool call after a compaction boundary or a wakeup
             firing, i.e. the sanctioned re-arm-first call
             (.claude/rules/schedule-wakeup-correctness.md § Re-arm FIRST). It
             restores the net at the START of a resumed turn, so no Skill
             follows it until that iteration closes, and before this class it
             read as `orphan`: an agent that compacted inside the window could
             never report ARMED-OK (zeta, 2026-09-25: 2 of its 3 arms). A real
             armed net, counted in arms_total, but NOT evidence that closes
             arm, so a window whose only arms are re-arms falls back to
             QUIET / NOT-ARMING instead of ARMED-OK.
  refused  : the arm's ScheduleWakeup tool_use is present but its tool_result
             carries is_error (e.g. `noop` is required when `stop` is not true —
             the CC 2.1.280 required-field refusal, g-115-10755). The call was
             EMITTED but NO net was set. This is the true silent-death form the
             batched/followed/orphan trio structurally miss: all three assume the
             600s net armed. `refused` is EXCLUDED from arms_total (it is not a
             real arm) and is counted separately.

Safety note: the deadman's protection is the ARMED 600s wakeup, present in the
batched/followed/orphan forms but NOT in `refused`. `batched` vs `followed` is a
QUALITY distinction (atomic vs split), not a safety one. `orphan`, `NOT-ARMING`
(flagged agent, no arm in window), `QUIET`, and `refused` are flagged as
non-compliant by --exit-on-noncompliance; a REFUSED verdict dominates the others
because a co-occurring healthy arm does not undo the window in which no net
existed.

Why this exists: the rollout must MEASURE arm behavior, not ship-and-assume. A
single good sample (one batched pair) is NOT evidence the arm fires correctly
in aggregate — only a transcript-wide tally is. This is the automated version
of that tally, per the Stage-3 plan.

Helpers `_load_agent_map` and `_parse_ts` are imported from
`aspirations-rejection-audit.py` — single source of truth shared with the
sibling Layer-C detective. Do NOT re-inline them. Without `--transcripts-dir`
it reads this project's transcripts in every Claude Code settings folder of
this machine (`_claude_records.project_dirs`).

Run modes:
  --since-hours <N>           # window (default 24)
  --json                      # machine-readable JSON
  --transcripts-dir <p>       # read this one folder instead
  --exit-on-noncompliance     # exit 1 if any FLAGGED agent is REFUSED, ORPHANS,
                              #   NOT-ARMING or QUIET in window (recurring/cron shape)
"""

import argparse
import importlib.util as _ilu
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _claude_records import project_dirs  # noqa: E402

# Single source of truth: reuse the sibling detective's transcript helpers.
# importlib-load (the filename is hyphenated, so a plain import is impossible).
# The sibling has no import-time side effects beyond defs + a safe predicate
# import, and its main() is __name__-guarded, so exec_module is side-effect-free.
_src = SCRIPT_DIR / "aspirations-rejection-audit.py"
_spec = _ilu.spec_from_file_location("_arja_helpers", _src)
_arja = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_arja)
_load_agent_map = _arja._load_agent_map
_parse_ts = _arja._parse_ts

SENTINEL = "<<autonomous-loop-dynamic>>"
DEADMAN_DELAY = 600
# A Skill(aspirations) in a LATER response this many seconds after the arm
# still counts as the loop re-entering (the split form). The threshold sits in
# the no-man's-land between two regimes: observed prompt re-entry gaps (split
# form: 11-188s in charlie's 24h sample) and the 600s deadman resurrection
# latency. 300s is comfortably above the largest observed re-entry gap (188s)
# and comfortably below 600s — so a HEALTHY split re-entry is classified
# `followed`, while a genuine text-death (whose only following Skill is the
# +600s resurrection, or none at all) still classifies `orphan`. Do NOT lower
# toward the observed-gap ceiling: a single outlier (the 188s arm) was
# false-flagged as orphan at 180s though the loop had plainly re-entered.
FOLLOW_WINDOW_S = 300
# System-entry subtypes after which the next tool call must be the re-arm:
# a compaction resume and a wakeup firing. Read in FILE order, never by
# timestamp: the compaction summary is stamped BEFORE its own boundary.
BOUNDARY_SUBTYPES = ("compact_boundary", "scheduled_task_fire")


def _parse_args():
    default_root = Path(__file__).resolve().parents[2]
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--since-hours", type=int, default=24)
    p.add_argument("--json", action="store_true")
    p.add_argument("--project-root", type=Path, default=default_root)
    p.add_argument("--transcripts-dir", type=Path, default=None)
    p.add_argument("--exit-on-noncompliance", action="store_true")
    return p.parse_args()


def _flagged_agents(project_root: Path) -> dict:
    """agent name -> bool (deadman ACTIVE for this agent).

    Default-ON since Stage 5 (2026-06-23): every agent is deadman-active
    UNLESS it carries an opt-out `deadman-disabled` flag in its session dir.
    (Pre-Stage-5 this checked the inverse opt-IN `deadman-enabled` flag.)
    """
    out = {}
    agents_parent = project_root / "agents"
    if not agents_parent.is_dir():
        return out
    try:
        for agent_dir in sorted(agents_parent.iterdir()):
            if not agent_dir.is_dir():
                continue
            session_dir = agent_dir / "session"
            if not session_dir.is_dir():
                continue
            out[agent_dir.name] = not (session_dir / "deadman-disabled").is_file()
    except OSError:
        pass
    return out


def _session_to_agent(project_root: Path) -> dict:
    """SID -> agent, combining the sibling's binding-based map with the
    per-agent running/latest-session-id pointers (which reliably attribute the
    CURRENTLY-active transcript even when a binding.yaml is absent)."""
    sid_map = dict(_load_agent_map(project_root))
    agents_parent = project_root / "agents"
    if agents_parent.is_dir():
        try:
            for agent_dir in agents_parent.iterdir():
                if not agent_dir.is_dir():
                    continue
                sdir = agent_dir / "session"
                for ptr in ("running-session-id", "latest-session-id"):
                    f = sdir / ptr
                    if f.is_file():
                        try:
                            sid = f.read_text(encoding="utf-8").strip()
                        except OSError:
                            continue
                        if sid and sid not in sid_map:
                            sid_map[sid] = agent_dir.name
        except OSError:
            pass
    return sid_map


def _collect_events(path: Path, cutoff: datetime):
    """One pass: return (arm_events, skill_msgids, skill_events).

    arm_events   : list of {ts_dt, ts_str, msg_id, tool_use_id, after_boundary,
                   refused} for ScheduleWakeup(600,sentinel). `refused` is True
                   iff the arm's tool_result carries is_error (the net was NOT
                   set) — g-115-10755. `after_boundary` is True iff the arm is
                   the first tool_use after a BOUNDARY_SUBTYPES entry.
    skill_msgids : set of message.id that contain a Skill(aspirations) tool_use
    skill_events : list of (ts_dt, msg_id) for Skill(aspirations) tool_uses

    The tool_result correlation is the outcome-2 fix: without it, a refused arm's
    tool_use alone counts as an arm, so a window with NO net reports SAFE. is_error
    is the harness's own authoritative flag; keying on it (rather than the specific
    refusal message text) catches ANY refusal, which is the correct breadth for a
    net-failure audit — narrowing to the noop message would miss other refusals.
    """
    arm_events = []
    skill_msgids = set()
    skill_events = []
    tool_results = {}   # tool_use_id -> bool(is_error); success is_error is None/absent -> False
    after_boundary = False  # set by a BOUNDARY_SUBTYPES entry, consumed by the next tool_use
    try:
        with open(path, "rb") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except (ValueError, json.JSONDecodeError):
                    continue
                ts_dt = _parse_ts(e.get("timestamp", ""))
                if ts_dt is None or ts_dt < cutoff:
                    continue
                if e.get("type") == "system" and e.get("subtype") in BOUNDARY_SUBTYPES:
                    after_boundary = True
                    continue
                msg = e.get("message") or {}
                if not isinstance(msg, dict):
                    continue
                mid = msg.get("id")
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    itype = item.get("type")
                    if itype == "tool_result":
                        # A ScheduleWakeup refusal lands as a tool_result with
                        # is_error truthy (measured: is_error True, content
                        # "`noop` is required when `stop` is not true."); a
                        # success has is_error None/absent + "Next wakeup
                        # scheduled for ...". bool() maps None/False/absent->False.
                        tid = item.get("tool_use_id")
                        if tid is not None:
                            tool_results[tid] = bool(item.get("is_error"))
                        continue
                    if itype != "tool_use":
                        continue
                    first_after_boundary, after_boundary = after_boundary, False
                    name = item.get("name")
                    inp = item.get("input") or {}
                    if name == "ScheduleWakeup":
                        ds = inp.get("delaySeconds")
                        pr = inp.get("prompt")
                        if (ds == DEADMAN_DELAY or ds == str(DEADMAN_DELAY)) and pr == SENTINEL:
                            arm_events.append({"ts_dt": ts_dt,
                                               "ts_str": e.get("timestamp", ""),
                                               "msg_id": mid,
                                               "tool_use_id": item.get("id"),
                                               "after_boundary": first_after_boundary})
                    elif name == "Skill":
                        # exact "aspirations" (the loop re-entry) — NOT
                        # "aspirations-spark", which precedes the pair on deep
                        # recurring closes.
                        if str(inp.get("skill") or inp.get("command") or "") == "aspirations":
                            if mid is not None:
                                skill_msgids.add(mid)
                            skill_events.append((ts_dt, mid))
    except OSError:
        pass
    # Correlate each arm with its result. A missing result (id absent from the
    # map — e.g. a truncated transcript) stays refused=False: never false-flag a
    # healthy arm as refused on absent evidence (verify-before-assuming); the
    # existing orphan/reentry logic still covers the "did the loop re-enter" axis.
    for a in arm_events:
        a["refused"] = tool_results.get(a.get("tool_use_id"), False)
    skill_events.sort(key=lambda x: x[0])
    return arm_events, skill_msgids, skill_events


def _classify_arms(arm_events, skill_msgids, skill_events) -> list:
    """Classify each arm: batched | followed | rearm | orphan.

    `rearm` is checked only after `followed`: a re-arm the loop happened to
    close within the window is simply followed.

    A non-batched arm is `followed` iff a later Skill(aspirations) re-enters
    its iteration within FOLLOW_WINDOW_S. Each Skill is assigned to the MOST
    RECENT non-batched arm preceding it — so one Skill marks at most one arm
    followed. Without that single-assignment rule, two arms clustered within
    the window both claim the same Skill, silently UNDERCOUNTING orphans (an
    arm whose own re-entry is missing borrows the next arm's Skill). The
    latest-preceding rule matches loop shape: a Skill re-enters the iteration
    that most recently armed. (deadman review, 2026-06-24)
    """
    arms = sorted(arm_events, key=lambda a: a["ts_dt"])
    klass = {}
    nonbatched = []
    for idx, a in enumerate(arms):
        mid = a["msg_id"]
        if mid is not None and mid in skill_msgids:
            klass[idx] = "batched"
        else:
            nonbatched.append(idx)
    followed = set()
    for ts_s, _m in skill_events:
        best = None
        for idx in nonbatched:
            a = arms[idx]
            if a["ts_dt"] <= ts_s and (ts_s - a["ts_dt"]).total_seconds() <= FOLLOW_WINDOW_S:
                if best is None or a["ts_dt"] > arms[best]["ts_dt"]:
                    best = idx
        if best is not None:
            followed.add(best)
    out = []
    for idx, a in enumerate(arms):
        if idx in klass:
            k = klass[idx]
        elif idx in followed:
            k = "followed"
        else:
            k = "rearm" if a.get("after_boundary") else "orphan"
        out.append({"ts": a["ts_str"], "klass": k})
    return out


def _age_str(iso_utc: str) -> str:
    """Human age ('Nm ago' / 'N.Nh ago' / 'N.Nd ago') for a UTC ISO timestamp."""
    t = _parse_ts(iso_utc)
    if t is None:
        return "n/a"
    secs = (datetime.now(timezone.utc) - t).total_seconds()
    if secs < 0:
        return "0m ago"
    if secs < 3600:
        return f"{int(secs / 60)}m ago"
    if secs < 86400:
        return f"{secs / 3600:.1f}h ago"
    return f"{secs / 86400:.1f}d ago"


def _verdict(flagged: bool, total: int, orphan: int, reentries: int = 0,
             refused: int = 0, rearm: int = 0) -> str:
    if not flagged:
        return "off"
    if refused > 0:
        # A deadman arm's ScheduleWakeup was REFUSED (tool_result is_error): the
        # tool_use is present but NO net was set — the exact silent-death failure
        # this audit exists to catch (). Dominates every other verdict
        # because a co-occurring healthy arm does not undo the window in which the
        # net was absent (rb-9668: ScheduleWakeup is the loop's resurrection
        # primitive). Placed BEFORE the total==0 block: refused arms are excluded
        # from arms_total, so an all-refused window has total==0 and would
        # otherwise be masked as NOT-ARMING/QUIET.
        return "REFUSED"
    # A re-arm restores the net at a resume; it says nothing about whether
    # CLOSES arm, so a window of re-arms alone is judged as having no close arm.
    if total - rearm == 0:
        # No deadman arm in the window. Split the two arms=0 shapes using the
        # loop-re-entry signal (Skill(aspirations) calls) — a hard transcript
        # fact needing no calibration:
        #   reentries>0 -> the loop demonstrably re-entered, but the PAIRED
        #     ScheduleWakeup arm is missing -> deadman is broken for this agent
        #     (high-confidence compliance failure).
        #   reentries==0 -> no closes in the window at all. Could be a benign
        #     long iteration / idle agent OR a real silent death. The transcript
        #     alone CANNOT tell these apart at a single snapshot — a legit
        #     backgrounded long run freezes the transcript exactly like a
        #     text-death does. So QUIET stays CONSERVATIVELY in the noncompliant
        #     set (never suppress a possible death); the human disambiguates via
        #     the inline last_activity annotation in _print_human. Auto-
        #     declassifying QUIET would need background-task awareness + cadence
        #     calibration — documented future work, deliberately not done here.
        if reentries > 0:
            return "NOT-ARMING"   # iterating but not arming — investigate
        return "QUIET"            # no closes in window — check last_activity
    if orphan > 0:
        return "ORPHANS"      # net armed but loop did not visibly re-enter (investigate)
    return "ARMED-OK"         # arming + loop re-enters every time (batched and/or split)


def _build_report(transcripts_dir, project_root: Path, since_hours: int) -> dict:
    """`transcripts_dir` None: this project's folder in every settings folder."""
    dirs = [transcripts_dir] if transcripts_dir else project_dirs(project_root.resolve())
    cutoff = datetime.now(timezone.utc) - timedelta(hours=since_hours)
    sid_to_agent = _session_to_agent(project_root)
    flagged = _flagged_agents(project_root)
    per_agent = {}
    def _blank(fl):
        return {"flagged": fl, "sids": [], "arms_total": 0,
                "batched": 0, "followed": 0, "orphan": 0, "rearm": 0, "reentries": 0,
                "refused": 0, "last_activity_utc": None, "last_arm_utc": None,
                "last_refused_utc": None}
    for agent in flagged:
        per_agent[agent] = _blank(flagged[agent])
    try:
        files = sorted(p for d in dirs for p in d.glob("*.jsonl"))
    except OSError:
        files = []
    for path in files:
        agent = sid_to_agent.get(path.stem)
        if agent is None:
            continue
        # Transcript file mtime = cheap liveness proxy (last time the agent
        # emitted/received anything). Recorded for ALL mapped files — even those
        # with no arms/reentries — so a fully-QUIET agent still gets a
        # last_activity annotation to disambiguate alive-vs-dead.
        try:
            m_iso = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            m_iso = None
        arm_events, skill_msgids, skill_events = _collect_events(path, cutoff)
        bucket = per_agent.setdefault(agent, _blank(flagged.get(agent, False)))
        if m_iso is not None and (bucket["last_activity_utc"] is None
                                  or m_iso > bucket["last_activity_utc"]):
            bucket["last_activity_utc"] = m_iso
        # reentries = loop re-entries (Skill(aspirations)) in window — collected
        # even when arms=0, which is exactly the NOT-ARMING-vs-QUIET discriminator.
        bucket["reentries"] += len(skill_events)
        if not arm_events:
            continue
        bucket["sids"].append(path.stem)
        # Refused arms (net NOT set) are NOT real arms: count them separately and
        # keep them out of the batched/followed/orphan classification, which all
        # assume the 600s net armed ().
        refused_arms = [a for a in arm_events if a.get("refused")]
        real_arms = [a for a in arm_events if not a.get("refused")]
        for a in refused_arms:
            bucket["refused"] += 1
            ts = a.get("ts_str", "")
            if ts and (bucket["last_refused_utc"] is None or ts > bucket["last_refused_utc"]):
                bucket["last_refused_utc"] = ts
        arms = _classify_arms(real_arms, skill_msgids, skill_events)
        for a in arms:
            bucket["arms_total"] += 1
            bucket[a["klass"]] += 1
            if bucket["last_arm_utc"] is None or a["ts"] > bucket["last_arm_utc"]:
                bucket["last_arm_utc"] = a["ts"]
    for agent, b in per_agent.items():
        b["batched_rate"] = (round(b["batched"] / b["arms_total"], 3)
                             if b["arms_total"] else None)
        b["verdict"] = _verdict(b["flagged"], b["arms_total"], b["orphan"],
                                b.get("reentries", 0), b.get("refused", 0),
                                b.get("rearm", 0))
    # QUIET stays in noncompliant (conservative — a possible silent death must
    # never be suppressed; the human disambiguates via the last_activity column).
    # REFUSED is the strongest non-compliant signal (a net was actively refused).
    bad = [a for a, b in per_agent.items()
           if b["verdict"] in ("REFUSED", "ORPHANS", "NOT-ARMING", "QUIET")]
    totals = {
        "since_hours": since_hours,
        "cutoff_utc": cutoff.isoformat(),
        "transcripts_dir": ", ".join(str(d) for d in dirs),
        "transcripts_dir_exists": any(d.exists() for d in dirs),
        "flagged_agents": sorted(a for a, v in flagged.items() if v),
        "noncompliant_agents": sorted(bad),
    }
    return {"totals": totals, "per_agent": per_agent}


def _print_human(report: dict) -> None:
    t = report["totals"]
    print(f"deadman-arm-audit window={t['since_hours']}h "
          f"flagged={t['flagged_agents']} noncompliant={t['noncompliant_agents']}")
    if not t["transcripts_dir_exists"]:
        print(f"(transcripts dir missing: {t['transcripts_dir']})")
        return
    for agent, b in sorted(report["per_agent"].items()):
        rate = "n/a" if b["batched_rate"] is None else f"{b['batched_rate']*100:.0f}%"
        last = (b["last_arm_utc"] or "")[:19]
        line = (f"  {agent:8} flag={'ON ' if b['flagged'] else 'off'} "
                f"verdict={b['verdict']:11} arms={b['arms_total']} "
                f"batched={b['batched']} followed={b['followed']} orphan={b['orphan']} "
                f"rearm={b.get('rearm', 0)} refused={b.get('refused', 0)} "
                f"batched_rate={rate} last_arm={last}")
        # For anything not cleanly ARMED-OK, append the disambiguation signals the
        # reader otherwise has to probe for by hand: loop re-entries (separates
        # iterating-not-arming from no-closes), last transcript activity age
        # (separates a live long-iteration from a real death), and — on a REFUSED
        # verdict — when the last net was refused.
        if b["verdict"] not in ("ARMED-OK", "off"):
            la = b.get("last_activity_utc")
            line += (f"  | reentries={b.get('reentries', 0)} "
                     f"last_activity={_age_str(la) if la else 'n/a'}")
            if b.get("refused", 0) > 0:
                lr = b.get("last_refused_utc")
                line += f" last_refused={_age_str(lr) if lr else 'n/a'}"
        print(line)


def main():
    args = _parse_args()
    report = _build_report(args.transcripts_dir, args.project_root, args.since_hours)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_human(report)
    if args.exit_on_noncompliance:
        sys.exit(1 if report["totals"]["noncompliant_agents"] else 0)
    sys.exit(0)


if __name__ == "__main__":
    main()
