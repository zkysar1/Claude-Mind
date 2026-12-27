#!/usr/bin/env python3
"""Pre-pass for /fresh-eyes-program --cadence: decide `no_change` from counts alone.

The full review reads The Program, every agent's Self, the world queue, recent
completions and two board channels, then scores nine signals for
self-assess-and-decide.sh. Since September its journals record `no_change` in
60 of 61 entries, and each of its three Program edits followed an owner
decision the Program had not yet caught up with. This script checks the quiet
case first and prints one verdict line:

    PREPASS: no_change  -- every check below is quiet; skip the briefing
    PREPASS: review     -- at least one check fired or could not be read

`no_change` needs ALL of:
  1. world/program.md has a readable `last_updated`, under 60 days old (the
     helper's act_now staleness leg is 60 days).
  2. The owner's standing directive, team-state `strategic_focus.set_at`, is
     not newer than that date. `set_at` moves only when the directive's own
     content is written (g-115-8292), so an acknowledgement does not trip it.
     A missing directive (null set_at) is quiet; an unreadable team state is not.
  3. No drift signal: zero unread posts in the last 60 days on the
     coordination or findings channel carrying one of Phase 2.6b's tags, and
     zero pending sq-012 / self_evolution questions (Phase 2.6). A single
     signal sends the review to the model, though the helper needs two to file.
  4. A full review (a general-board post tagged fresh-eyes-program whose text
     is not a pre-pass post) ran in the last 30 days, so the model still reads
     the whole picture at least monthly.

Anything unreadable is a `review`, never a `no_change` (guard-1974). On
`no_change` it also prints the signals envelope to pipe into
self-assess-and-decide.sh, holding only what was counted: the model's three
judgment scores are left out, so the helper's defaults apply and the journal
line says they were not scored. With --json the script prints the inputs and
reasons.

Exit 0 on both verdicts; read the PREPASS line, not the exit code.

--drift-posts runs only the board leg, for Phase 2.6b: the same two reads,
kept to posts carrying one of DRIFT_TAGS (the tag list's one home). Per
channel it prints `== <channel>: kept K of M unread posts (60d) ==` and each
kept post as one JSON line, then a `board_signals:` line. A read that fails,
times out or prints a line that is not a JSON object prints
`drift-posts: not read (<channel>: <why>)` and makes the total
`board_signals: unknown (...)`, never a number; only reads that all succeeded
may print `no drift posts`, with the count scanned. Exit 0 either way.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import date, datetime, timedelta

from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

STALE_DAYS = 60
SIGNAL_WINDOW_DAYS = 60
FULL_REVIEW_MAX_DAYS = 30
# Phase 2.6b's tags; the skill reads them from here. Only self-drift-gate and
# program-alignment have confirmed writers: add a tag once a writer emits it
# (core/config/rationale/fresh-eyes-review-signal-history.md § fresh-eyes-program 2.6b).
DRIFT_TAGS = {"self-drift-gate", "program-alignment", "program_drift",
              "program-drift", "self_evolution", "self-drift"}
DRIFT_CHANNELS = ("coordination", "findings")
TAG = "fresh-eyes-program"
FULL_POST_PREFIX = "Fresh-eyes PROGRAM review completed"
PREPASS_POST_PREFIX = "Fresh-eyes PROGRAM pre-pass"


def _day(v):
    """ISO date or datetime string (or date) -> date, else None."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def decide(inp: dict) -> dict:
    """Pure decision over gathered inputs. Missing input -> review."""
    reasons = []
    today = _day(inp.get("today"))
    program_day = _day(inp.get("program_last_updated"))
    stale = None
    if program_day is None or today is None:
        reasons.append("program.md last_updated unreadable")
    else:
        stale = (today - program_day).days
        if stale >= STALE_DAYS:
            reasons.append("program.md not updated in {} days".format(stale))

    focus = inp.get("strategic_focus")
    if not isinstance(focus, dict):
        reasons.append("strategic_focus unreadable")
    elif focus.get("set_at"):
        set_day = _day(focus.get("set_at"))
        if set_day is None:
            reasons.append("strategic_focus.set_at unreadable")
        elif program_day is not None and set_day > program_day:
            reasons.append("owner directive {} newer than program.md {}".format(
                set_day, program_day))

    board = inp.get("board_signals")
    pq = inp.get("pq_signals")
    if not isinstance(board, int):
        reasons.append("drift board channels unreadable")
    if not isinstance(pq, int):
        reasons.append("pending questions unreadable")
    if isinstance(board, int) and isinstance(pq, int) and board + pq > 0:
        reasons.append("{} drift signal(s)".format(board + pq))

    last_full = _day(inp.get("last_full_review"))
    if inp.get("last_full_review") is None:
        reasons.append("no full review in {} days".format(FULL_REVIEW_MAX_DAYS))
    elif last_full is None:
        reasons.append("last full review date unreadable")
    elif today is not None and (today - last_full).days > FULL_REVIEW_MAX_DAYS:
        reasons.append("last full review {} is over {} days old".format(
            last_full, FULL_REVIEW_MAX_DAYS))

    out = {"verdict": "review" if reasons else "no_change", "reasons": reasons,
           "program_last_updated": str(program_day) if program_day else None,
           "directive_set_at": (focus or {}).get("set_at") if isinstance(focus, dict) else None,
           "board_signals": board, "pq_signals": pq,
           "last_full_review": str(last_full) if last_full else None}
    if not reasons:
        out["signals"] = {"self_evolution_signals_count": 0,
                          "confirming_signal_count": 0,
                          "self_last_updated_days": stale,
                          "explicit_user_directive": False}
    return out


def _parse(text: str) -> tuple:
    """board-read --json output -> (rows, items that are not JSON objects)."""
    text = (text or "").strip()
    if not text:
        return [], 0
    try:
        val = json.loads(text)
        items = val if isinstance(val, list) else [val]
        rows = [r for r in items if isinstance(r, dict)]
        return rows, len(items) - len(rows)
    except json.JSONDecodeError:
        pass
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    return rows, bad


def _rows(text: str) -> list:
    """board-read --json output: a JSON array, or one JSON object per line."""
    return _parse(text)[0]


def _run(cmd) -> str | None:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    return r.stdout if r.returncode == 0 else None


def _drift_read(channel: str, run=None) -> str | None:
    """One Phase 2.6b board read, as gather() and --drift-posts both make it."""
    return (run or _run)(bash_cmd(SCRIPTS / "board-read.sh", "--channel", channel,
                                  "--since", "{}d".format(SIGNAL_WINDOW_DAYS),
                                  "--unread-only", "--json"))


def _is_drift(row: dict) -> bool:
    return bool(DRIFT_TAGS & set(row.get("tags") or []))


# board-read.sh's whole answer for a channel without a post (exit 0, not JSON);
# board-window.py, feedback-scores.py, idle-signals.py and prime-board-lines.py
# read the same sentence.
ABSENT_MARK = "is empty or does not exist."


def drift_posts(run=None) -> list:
    """--drift-posts output lines. A channel not read makes the total unknown."""
    lines, kept_total, scanned, unread = [], 0, 0, []
    for channel in DRIFT_CHANNELS:
        why = None
        try:
            out = _drift_read(channel, run)
        except subprocess.TimeoutExpired as e:
            out, why = None, "timed out after {}s".format(e.timeout)
        except Exception as e:  # noqa: BLE001 -- any failure is a channel not read
            out, why = None, "{}: {}".format(type(e).__name__, e)
        if out is None:
            why = why or "board-read.sh exited non-zero"
        else:
            # A channel without a post answers with this one sentence, not with JSON.
            rows, bad = ([], 0) if out.strip().endswith(ABSENT_MARK) else _parse(out)
            if bad:
                why = "{} line(s) not a JSON object".format(bad)
        if why:
            unread.append(channel)
            lines.append("drift-posts: not read ({}: {})".format(channel, why))
            continue
        kept = [r for r in rows if _is_drift(r)]
        kept_total += len(kept)
        scanned += len(rows)
        lines.append("== {}: kept {} of {} unread posts ({}d) ==".format(
            channel, len(kept), len(rows), SIGNAL_WINDOW_DAYS))
        lines.extend(json.dumps(r, default=str) for r in kept)
    if unread:
        lines.append("board_signals: unknown ({} not read)".format(" and ".join(unread)))
    elif kept_total:
        lines.append("board_signals: {} (of {} unread posts scanned)".format(kept_total, scanned))
    else:
        lines.append("board_signals: 0 -- no drift posts in {} unread posts scanned".format(scanned))
    return lines


def last_full_review(posts: list) -> str | None:
    """Newest timestamp of a tagged general-board post that is not a pre-pass."""
    full = [str(p.get("timestamp")) for p in posts
            if TAG in (p.get("tags") or [])
            and not str(p.get("text") or "").startswith(PREPASS_POST_PREFIX)
            and p.get("timestamp")]
    return max(full) if full else None


def gather() -> dict:
    inp = {"today": datetime.now().strftime("%Y-%m-%d")}
    try:
        import yaml
        text = _run(bash_cmd(SCRIPTS / "world-cat.sh", "program.md")) or ""
        if text.startswith("---"):
            front = yaml.safe_load(text.split("---", 2)[1]) or {}
            inp["program_last_updated"] = front.get("last_updated")
    except Exception:
        pass
    try:
        out = _run(bash_cmd(SCRIPTS / "team-state-read.sh",
                            "--field", "strategic_focus", "--json"))
        val = json.loads(out) if out else None
        inp["strategic_focus"] = val if isinstance(val, dict) else None
    except Exception:
        inp["strategic_focus"] = None
    try:
        count = 0
        for channel in DRIFT_CHANNELS:
            out = _drift_read(channel)
            if out is None:
                raise RuntimeError(channel)
            count += sum(1 for r in _rows(out) if _is_drift(r))
        inp["board_signals"] = count
    except Exception:
        inp["board_signals"] = None
    try:
        out = _run(bash_cmd(SCRIPTS / "pending-questions-read.sh",
                            "--all-agents", "--status", "pending"))
        rows = json.loads(out) if out is not None else None
        cutoff = str(date.today() - timedelta(days=SIGNAL_WINDOW_DAYS))
        inp["pq_signals"] = None if not isinstance(rows, list) else sum(
            1 for q in rows if isinstance(q, dict)
            and (str(q.get("id", "")).startswith("sq-012")
                 or "self_evolution" in (q.get("tags") or []))
            and str(q.get("created") or q.get("created_at") or "9999") >= cutoff)
    except Exception:
        inp["pq_signals"] = None
    try:
        spec = importlib.util.spec_from_file_location(
            "fecc", SCRIPTS / "fresh-eyes-cadence-check.py")
        fecc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fecc)
        posts = fecc._board_posts(FULL_REVIEW_MAX_DAYS * 24)
        inp["last_full_review"] = last_full_review(posts)
    except Exception:
        inp["last_full_review"] = "unreadable"
    return inp


def selftest() -> int:
    quiet = {"today": "2026-12-18", "program_last_updated": "2026-12-01",
             "strategic_focus": {"set_at": "2026-11-13T10:00:00", "primary": "asp-1"},
             "board_signals": 0, "pq_signals": 0, "last_full_review": "2026-12-05T03:00:00"}
    r = decide(quiet)
    assert r["verdict"] == "no_change", r
    assert r["signals"]["self_last_updated_days"] == 17, r
    assert "portfolio_drift_score" not in r["signals"], r
    assert decide(dict(quiet, strategic_focus={"set_at": None}))["verdict"] == "no_change"
    cases = [
        ("program_last_updated", None, "program.md last_updated unreadable"),
        ("program_last_updated", "2026-10-01", "program.md not updated in 78 days"),
        ("strategic_focus", {"set_at": "2026-12-02T09:00:00"},
         "owner directive 2026-12-02 newer than program.md 2026-12-01"),
        ("strategic_focus", None, "strategic_focus unreadable"),
        ("strategic_focus", {"set_at": "soon"}, "strategic_focus.set_at unreadable"),
        ("board_signals", 1, "1 drift signal(s)"),
        ("board_signals", None, "drift board channels unreadable"),
        ("pq_signals", 2, "2 drift signal(s)"),
        ("pq_signals", None, "pending questions unreadable"),
        ("last_full_review", None, "no full review in 30 days"),
        ("last_full_review", "unreadable", "last full review date unreadable"),
        ("last_full_review", "2026-11-10T00:00:00",
         "last full review 2026-11-10 is over 30 days old"),
    ]
    for key, val, reason in cases:
        r = decide(dict(quiet, **{key: val}))
        assert r["verdict"] == "review" and reason in r["reasons"], (key, r)
        assert "signals" not in r
    posts = [{"tags": [TAG], "timestamp": "2026-12-15T01:00:00",
              "text": PREPASS_POST_PREFIX + ": no_change"},
             {"tags": [TAG], "timestamp": "2026-12-04T01:00:00",
              "text": FULL_POST_PREFIX + "; briefing archived. Decision: no_change."},
             {"tags": ["other"], "timestamp": "2026-12-16T01:00:00", "text": "x"}]
    assert last_full_review(posts) == "2026-12-04T01:00:00"
    assert last_full_review(posts[:1]) is None
    assert _rows('[{"a": 1}]') == [{"a": 1}] and _rows('{"a": 1}\n{"b": 2}\n') == [{"a": 1}, {"b": 2}]
    feed = {"coordination": '{"tags": ["self-drift-gate"], "id": "m1"}\n{"tags": ["x"]}\n',
            "findings": ""}
    run = lambda cmd: feed[cmd[cmd.index("--channel") + 1]]  # noqa: E731
    assert drift_posts(run)[-1] == "board_signals: 1 (of 2 unread posts scanned)"
    feed["findings"] = "not json"
    assert drift_posts(run)[-1] == "board_signals: unknown (findings not read)"
    print("fresh-eyes-program-prepass selftest: OK ({} cases)".format(len(cases) + 6))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="print inputs and verdict as JSON")
    mode.add_argument("--drift-posts", action="store_true",
                      help="Phase 2.6b: print only the board posts carrying a drift tag")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.drift_posts:
        print("\n".join(drift_posts()))
        return 0
    inp = gather()
    out = decide(inp)
    if args.json:
        print(json.dumps({"inputs": inp, **out}, indent=2, default=str))
    else:
        line = "PREPASS: " + out["verdict"]
        if out["reasons"]:
            line += " -- " + "; ".join(out["reasons"])
        print(line)
        if out.get("signals"):
            print("SIGNALS: " + json.dumps(out["signals"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
