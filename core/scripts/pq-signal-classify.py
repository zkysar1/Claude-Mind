#!/usr/bin/env python3
"""Mechanize the decidable half of fresh-eyes Phase 2.3 pending-question signals.

Phase 2.3 of `.claude/skills/fresh-eyes-review/SKILL.md` reads the pending
questions (`pending-questions-read.sh`) and the decisions board
(`board-read.sh --channel decisions --since 30d`) whole, and the model applied
every filter by hand: a 30-day window, a terminal-status exclusion, and a
`type` / `self.md` test that must run BEFORE any subject-matter judgment. A
misreading of that last test produced 23 consecutive false P=0 readings
(guard-5433). guard-399: write the baseline for the decidable part and let the
model's step be enrichment on top of it. This is the sibling of
`board-signal-classify.py` (Phase 2.3b), with different inputs.

WHAT THIS DECIDES:

  WINDOW    — a record whose date (`created` on a question, `timestamp` on a
              post) is older than --since is `out_of_window`. A record with no
              readable date is KEPT: it cannot be shown to be old, and a
              dropped signal is the defect guard-5433 measured.
  CONSUMED  — a question whose `status` is closed
              (`_pending_question_status.is_closed`, the vocabulary's one
              source) is rejected as `terminal:<status>`. A consumed signal is
              not change-pressure (g-115-2486 on this surface). A decisions
              post of type `self-change` that names this agent's self.md records
              a revision already applied, so it is rejected as
              `consumed:self-change`: counted, each Self edit would push this
              review toward `act_later` for 30 days.
  SIGNAL    — `type == "scope-decision"`, or text naming
              `agents/<agent>/self.md`, IS a pq_signal, whatever product, repo
              or goal occasioned it.

WHAT THIS REFUSES TO DECIDE:

  Whether any OTHER surviving record is a decision about this agent's own
  purpose, role, lane or scope. Only reading the text answers that, so every
  such record is listed under `judge` with its text, and nothing is guessed.

`pq_signals_upper_bound` is `len(pq_signals) + len(judge)`: the count when every
`judge` verdict comes back "about me". It is an upper bound, never the answer.
`rejected` names every dropped record with its reason, so the step's "name the
records you rejected before recording a zero" holds by construction, and
`fields_seen` re-probes the schema on every run.

Exit 0 with the JSON result; exit 2 when --agent is missing, --since is not a
duration, or either source is unreadable (a blind source is never a zero).

Usage:
  bash core/scripts/pq-signal-classify.sh --agent alpha [--since 30d]
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580)
from _stdio import reconfigure_stdio  # noqa: E402
import _pending_question_status as pqs  # noqa: E402
import peer_surface as ps  # noqa: E402

reconfigure_stdio()

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
PQ = "pending_questions"
BOARD = "decisions_board"
DATE_KEY = {PQ: "created", BOARD: "timestamp"}
TEXT_KEYS = {PQ: ("question", "default_action", "context"), BOARD: ("text",)}
SIGNAL_TYPE = "scope-decision"
APPLIED_TYPE = "self-change"  # the record of a Self revision already applied
_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


class Unreadable(Exception):
    """A source could not be read; the caller must not report a zero."""


def parse_since(text):
    m = re.fullmatch(r"\s*(\d+)\s*([mhdw])\s*", str(text or ""))
    if not m:
        raise ValueError("--since must be <N>m|h|d|w, got %r" % text)
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


def _parse_date(value):
    """Naive-UTC datetime from an ISO date or datetime, or None."""
    if value in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _run(argv, env):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                       env=env)
    return p.returncode, p.stdout, p.stderr


def read_sources(agent, since, runner=_run):
    """{source: rows} from the two readers Phase 2.3 named; raises Unreadable."""
    env = dict(os.environ, MIND_AGENT=agent)
    rc, out, err = runner(bash_cmd(os.path.join(SCRIPTS, "pending-questions-read.sh")), env)
    # The reader is fail-open: an unreadable file or goal store warns on stderr
    # and still exits 0 with the rows it could see. Every such warning carries
    # this tag, and every one means a leg was blind.
    blind = [ln for ln in (err or "").splitlines() if "[pending-questions-read]" in ln]
    if rc != 0 or blind:
        raise Unreadable("pending-questions-read rc=%d: %s"
                         % (rc, (" ".join(blind) or err or "").strip()[:300]))
    try:
        pq_rows = json.loads(out)
    except ValueError as exc:
        raise Unreadable("pending-questions-read returned non-JSON: %s" % exc)
    if not isinstance(pq_rows, list):
        raise Unreadable("pending-questions-read did not return a list")

    rc, out, err = runner(bash_cmd(os.path.join(SCRIPTS, "board-read.sh"),
                                   "--channel", "decisions", "--since", since,
                                   "--json"), env)
    if rc != 0:
        raise Unreadable("board-read rc=%d: %s" % (rc, (err or "").strip()[:300]))
    lines = [ln for ln in (out or "").splitlines() if ln.strip()]
    # Output is JSONL. A line that is not a post (bad JSON, an error object)
    # means the read did not return the channel, so it is not skipped.
    board_rows = [r for r in ps.parse_jsonl(lines)
                  if isinstance(r, dict) and "id" in r]
    if len(board_rows) != len(lines):
        raise Unreadable("board-read returned %d line(s) that are not posts"
                         % (len(lines) - len(board_rows)))
    return {PQ: [r for r in pq_rows if isinstance(r, dict)], BOARD: board_rows}


def _text(row, source):
    return "\n".join(str(row.get(k) or "") for k in TEXT_KEYS[source]).strip()


def classify(sources, agent, window, now):
    start = now - window
    self_md = re.compile(r"(?<![\w.-])(?:agents/)?%s/self\.md\b" % re.escape(agent),
                         re.IGNORECASE)
    out = {
        "agent": agent,
        "window_start": start.isoformat(timespec="seconds"),
        "pq_signals": [],
        "judge": [],
        "rejected": [],
        "fields_seen": {},
    }
    for source in (PQ, BOARD):
        rows = sources.get(source) or []
        n = len(rows)
        date_key = DATE_KEY[source]
        out["fields_seen"][source] = {
            key: "%d/%d" % (sum(1 for r in rows if r.get(key) not in (None, "")), n)
            for key in ("type", "status", date_key)
        }
        for row in rows:
            rid = row.get("id")
            when = _parse_date(row.get(date_key))
            if when is not None and when < start:
                out["rejected"].append({"id": rid, "source": source,
                                        "reason": "out_of_window"})
                continue
            status = pqs.normalize(row.get("status"))
            if source == PQ and pqs.is_closed(status):
                out["rejected"].append({"id": rid, "source": source,
                                        "reason": "terminal:%s" % status})
                continue
            text = _text(row, source)
            post_type = str(row.get("type") or "").strip().lower()
            why = None
            if post_type == SIGNAL_TYPE:
                why = "type:%s" % SIGNAL_TYPE
            elif self_md.search(text):
                if source == BOARD and post_type == APPLIED_TYPE:
                    out["rejected"].append({"id": rid, "source": source,
                                            "reason": "consumed:%s" % APPLIED_TYPE})
                    continue
                why = "names_self_md"
            entry = {"id": rid, "source": source}
            if why:
                entry["why"] = why
                out["pq_signals"].append(entry)
                continue
            entry.update({"type": row.get("type"), "text": text})
            if source == BOARD:
                entry["author"] = row.get("author")
            if when is None:
                entry["date_unreadable"] = True
            out["judge"].append(entry)
    out["pq_signals_upper_bound"] = len(out["pq_signals"]) + len(out["judge"])
    return out


def main(argv=None, runner=_run, now=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""),
                    help="the reading agent (default: $MIND_AGENT)")
    ap.add_argument("--since", default="30d",
                    help="window, <N>m|h|d|w (default: 30d)")
    args = ap.parse_args(argv)

    if not args.agent:
        print("pq-signal-classify: --agent is required (or set MIND_AGENT)",
              file=sys.stderr)
        return 2
    try:
        window = parse_since(args.since)
    except ValueError as exc:
        print("pq-signal-classify: %s" % exc, file=sys.stderr)
        return 2
    try:
        sources = read_sources(args.agent, args.since, runner)
    except (Unreadable, OSError, subprocess.SubprocessError) as exc:
        print("pq-signal-classify: source unreadable, no count: %s" % exc,
              file=sys.stderr)
        return 2

    if now is None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
    result = classify(sources, args.agent, window, now)
    result["since"] = args.since
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
