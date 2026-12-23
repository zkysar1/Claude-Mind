#!/usr/bin/env python3
"""Partner lines for aspirations-precheck Phase 0-pre.0.

Reads the team state as JSON on stdin (the output of `team-state-read.sh
--json`, already composed: retired rows are dropped there) and prints the
iteration header's partner and inbox-backlog lines. The phase used to load the
whole team-state document into the model so it could pick out a partner and
work out ages by hand; this prints only the lines.

One line per agent other than this one (sorted by name):

  - each live claim, read from BOTH claim surfaces, as coordination.md
    "in_flight Field" requires: `in_flight` is written only by the REDUCER
    Body and `in_flight_bodies.<sid>` by every other Body, and workers execute
    most units, so a reader of `in_flight` alone sees no claim at all on the
    ordinary worker-executed goal (measured 2026-08-16: null for all five
    agents while the bodies carried 7 live claims). Staleness is the reaper's
    job (body_row_reaper.py), so no freshness filter is applied here;
  - otherwise, `last_active`;
  - otherwise nothing.

Then `inbox-alert-backlog=...` when `inbox_alert_backlog.count > 0`.

This agent is MIND_AGENT, else MIND_AGENT; with neither set every agent is
listed. Ages are minutes against naive UTC, the framework's timestamp posture.

Fail-open: input that is not a JSON object prints nothing, and says so on
stderr, and exits 0.

--detail [--completions N] serves the fresh-eyes partner reads (review 2.6,
program 2.3/2.5), which used to load the whole document (its core object
alone measured 86 KB, past the 30,000-character tool-result cut). One block
per other agent: the claim lines from both surfaces, then `last_active` as
the raw value and its age, `current_focus`, `live_phase`,
`session_goals_completed` (a missing field prints `(none)`). Then the newest
N `recent_completions` by `completed_at` (default 5; 0 omits them), each
key_finding whole. No liveness verdict is drawn from any age:
check-team-state-before-silent.md gives that to liveness-check.sh. --detail
is strict: input that is not a JSON object, or has no `agent_status` object,
prints `team-state UNREADABLE (<reason>)` on stderr and exits 3, never an
empty partner list; a readable list with no other agent says so in a line.

Usage: bash core/scripts/team-state-read.sh --json | bash core/scripts/partner-snapshot.sh
       ... | partner-snapshot.sh --detail [--completions N]
       partner-snapshot.sh --selftest
"""
import json
import os
import sys
from datetime import datetime, timezone


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_ts(v):
    if not v:
        return None
    try:
        ts = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _age(v, now):
    ts = _parse_ts(v)
    if ts is None:
        return "?m ago"
    return f"{(now - ts).total_seconds() / 60:.0f}m ago"


def _claim(label, name, c, now):
    title = str(c.get("title") or "")[:40]
    return (f"▸ Partner ({name}): {label} {c.get('goal_id')} '{title}' "
            f"phase={c.get('phase')} ({_age(c.get('claimed_at'), now)})")


def render(state, self_name, now):
    """Return the header lines for a team-state dict."""
    lines = []
    status = state.get("agent_status")
    if not isinstance(status, dict):
        status = {}
    for name in sorted(status):
        if name == self_name:
            continue
        row = status[name]
        if not isinstance(row, dict):
            continue
        claims = []
        reducer = row.get("in_flight")
        if isinstance(reducer, dict) and reducer.get("goal_id"):
            claims.append(_claim("in_flight", name, reducer, now))
        bodies = row.get("in_flight_bodies")
        if isinstance(bodies, dict):
            for sid in sorted(bodies):
                c = bodies[sid]
                if isinstance(c, dict) and c.get("goal_id"):
                    claims.append(_claim("body in_flight", name, c, now))
        if claims:
            lines.extend(claims)
        elif row.get("last_active"):
            lines.append(f"▸ Partner ({name}): no in_flight | last_active "
                         f"{_age(row.get('last_active'), now)}")
    backlog = state.get("inbox_alert_backlog")
    if isinstance(backlog, dict):
        try:
            count = int(backlog.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            lines.append(f"▸ inbox-alert-backlog={count} "
                         f"oldest={backlog.get('oldest_age_hours')}h "
                         f"goal={backlog.get('oldest_goal_id')}")
    return lines


def _field(row, key):
    v = row.get(key)
    return "(none)" if v is None or v == "" else v


def render_detail(state, self_name, now, completions):
    """Return the --detail lines; agent_status must already be a dict."""
    lines = []
    status = state["agent_status"]
    for name in sorted(status):
        if name == self_name:
            continue
        row = status[name]
        if not isinstance(row, dict):
            lines.append(f"▸ Partner ({name}): row is not an object")
            continue
        lines.append(f"▸ Partner ({name})")
        claims = []
        reducer = row.get("in_flight")
        if isinstance(reducer, dict) and reducer.get("goal_id"):
            claims.append(_claim("in_flight", name, reducer, now))
        bodies = row.get("in_flight_bodies")
        if isinstance(bodies, dict):
            for sid in sorted(bodies):
                c = bodies[sid]
                if isinstance(c, dict) and c.get("goal_id"):
                    claims.append(_claim("body in_flight", name, c, now))
        prefix = f"▸ Partner ({name}): "
        lines.extend("  " + c[len(prefix):] for c in claims)
        if not claims:
            lines.append("  no in_flight")
        la = row.get("last_active")
        lines.append(f"  last_active {la} ({_age(la, now)})" if la
                     else "  last_active (none)")
        for key in ("current_focus", "live_phase", "session_goals_completed"):
            lines.append(f"  {key}: {_field(row, key)}")
    if not lines:
        lines.append("▸ Partners: none in agent_status"
                     + (f" other than {self_name}" if self_name else ""))
    if completions > 0:
        recent = state.get("recent_completions")
        if recent is None:
            lines.append("recent completions: field absent")
        elif not isinstance(recent, list):
            lines.append("recent completions: field is not a list")
        else:
            rows = [r for r in recent if isinstance(r, dict)]
            floor = datetime.min
            rows.sort(key=lambda r: _parse_ts(r.get("completed_at")) or floor,
                      reverse=True)
            lines.append(f"recent completions (newest {min(completions, len(rows))} "
                         f"of {len(rows)}):")
            for r in rows[:completions]:
                finding = r.get("key_finding") or f"(no key_finding) title: {r.get('title')}"
                finding = " ".join(str(finding).split())
                lines.append(f"  {r.get('goal_id')} | {r.get('completed_by')} | "
                             f"{r.get('completed_at')} | {finding}")
    return lines


def _selftest():
    now = datetime(2026, 12, 18, 12, 0, 0)
    state = {
        "agent_status": {
            "alpha": {"in_flight": {"goal_id": "g-1-01", "title": "x" * 50,
                                    "phase": 4, "claimed_at": "2026-12-18T11:30:00"}},
            "bravo": {"in_flight": None,
                      "in_flight_bodies": {"s2": {"goal_id": "g-2-02", "title": "b",
                                                  "phase": 4,
                                                  "claimed_at": "2026-12-18T11:55:00"}}},
            "charlie": {"last_active": "2026-12-18T10:00:00Z"},
            "delta": {},
            "echo": {"last_active": "2026-12-18T11:59:00"},
        },
        "inbox_alert_backlog": {"count": 3, "oldest_age_hours": 7, "oldest_goal_id": "g-9-1"},
    }
    got = render(state, "echo", now)
    want = [
        "▸ Partner (alpha): in_flight g-1-01 '" + "x" * 40 + "' phase=4 (30m ago)",
        "▸ Partner (bravo): body in_flight g-2-02 'b' phase=4 (5m ago)",
        "▸ Partner (charlie): no in_flight | last_active 120m ago",
        "▸ inbox-alert-backlog=3 oldest=7h goal=g-9-1",
    ]
    assert got == want, got
    assert render({"inbox_alert_backlog": {"count": 0}}, "a", now) == []
    state["recent_completions"] = [
        {"goal_id": "g-1-01", "completed_by": "alpha",
         "completed_at": "2026-12-18T09:00:00", "key_finding": "old"},
        {"goal_id": "g-2-01", "completed_by": "bravo",
         "completed_at": "2026-12-18T11:00:00", "key_finding": "new  line"}]
    got = render_detail(state, "echo", now, 1)
    assert got[got.index("▸ Partner (charlie)"):got.index("▸ Partner (delta)")] == [
        "▸ Partner (charlie)", "  no in_flight",
        "  last_active 2026-12-18T10:00:00Z (120m ago)", "  current_focus: (none)",
        "  live_phase: (none)", "  session_goals_completed: (none)"], got
    assert got[-2:] == ["recent completions (newest 1 of 2):",
                        "  g-2-01 | bravo | 2026-12-18T11:00:00 | new line"], got
    print("partner-snapshot selftest: ok")


def _args(rest):
    """Return (detail, completions), or None for a refused argv."""
    if not rest:
        return False, 0
    if rest[0] != "--detail":
        return None
    if len(rest) == 1:
        return True, 5
    if (len(rest) == 3 and rest[1] == "--completions"
            and rest[2].isascii() and rest[2].isdigit()):
        return True, int(rest[2])
    return None


def main(argv):
    if argv[1:] == ["--selftest"]:
        _selftest()
        return 0
    parsed = _args(argv[1:])
    if parsed is None:
        print("usage: team-state-read.sh --json | partner-snapshot.sh "
              "[--detail [--completions N]] | --selftest", file=sys.stderr)
        return 2
    detail, completions = parsed
    raw = sys.stdin.read().strip()
    try:
        state = json.loads(raw) if raw else None
    except ValueError:
        state = None
    self_name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or None
    if detail:
        if not isinstance(state, dict):
            why = "empty input" if not raw else "not a JSON object"
        elif not isinstance(state.get("agent_status"), dict):
            why = "no agent_status object"
        else:
            why = None
        if why:
            print(f"partner-snapshot: team-state UNREADABLE ({why})", file=sys.stderr)
            return 3
        for line in render_detail(state, self_name, _now(), completions):
            print(line)
        return 0
    if not isinstance(state, dict):
        print("partner-snapshot: team-state read was not a JSON object; nothing shown",
              file=sys.stderr)
        return 0
    for line in render(state, self_name, _now()):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
