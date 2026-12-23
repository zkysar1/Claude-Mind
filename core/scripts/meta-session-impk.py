#!/usr/bin/env python3
"""This session's imp@k and the meta.yaml values the session review writes.

aspirations-consolidate Step 8.65 used to read meta.yaml and the WHOLE
improvement-velocity store (one entry per goal close, thousands of entries) into
context, pick out "this session's goal_ids" by hand, average their
learning_value and write "overall_imp_k: recomputed rolling average". The hand
step was under-determined twice over:

  * Step 5's wm-reset has already emptied loop_state by Step 8.65, so the
    session's goal ids survive only in whatever the model still holds from the
    Step 4 read; and a recurring goal's id matches its entries from every
    earlier session too.
  * "rolling average" named no formula. The agents' journals show the
    cumulative mean over sessions, (overall * N + session) / (N + 1), and that
    is the formula used here.

It also wrote a session_imp_k of 0.0 when the session had no entries, which
pulls the overall mean down and counts a session that measured nothing.

This script reads both files once and prints one line (or JSON with --json):

  * the session's entries: those dated at or after --since (the WM
    session_start, which survives the reset) and, when --goal-ids is given,
    whose goal_id is in that list; the count the goal filter dropped is shown,
    since a shared velocity store holds other Bodies' closes in the same window;
  * session_imp_k, the mean numeric learning_value (non-numeric values are
    counted and left out);
  * the stored overall_imp_k over sessions_evaluated, the delta and its
    direction (UP or DOWN past 0.1, else flat);
  * the three values to write. With no session entries the status is
    no-entries and nothing should be written.

It writes nothing: the skill writes the printed values with meta-set.sh.

Usage:
    meta-session-impk.sh --since <ISO> [--goal-ids g-1,g-2] [--meta-dir DIR] [--json]

Exit codes: 0 report printed (status ok, no-entries or absent); 2 bad
arguments, an unreadable or unparseable file, or an unresolved meta root.
"""

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

THRESHOLD = 0.1


class ReadError(Exception):
    pass


def iso(val):
    """A YAML scalar as a T-separated naive ISO string ('' when unusable).

    PyYAML turns an unquoted timestamp into a datetime whose str() has a space,
    which sorts before the T form, so normalise both sides the same way.
    """
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            val = (val - val.utcoffset()).replace(tzinfo=None)
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return ""
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return s
        return iso(d)
    return ""


def number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def meta_dir(arg):
    if arg:
        return Path(arg)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _paths import META_DIR
    except Exception as e:
        raise ReadError("meta root unresolved: %s" % e)
    if not META_DIR:
        raise ReadError("meta root unresolved: no meta path configured")
    return Path(META_DIR)


def load_yaml(p):
    if not p.exists():
        return None
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ReadError("cannot read %s: %s" % (p, e))
    if "\x00" in raw:
        raise ReadError("%s: %d NUL bytes (sync corruption)" % (p.name, raw.count("\x00")))
    try:
        import yaml
    except ImportError:
        raise ReadError("PyYAML not installed")
    try:
        data = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as e:
        raise ReadError("cannot parse %s: %s" % (p.name, str(e).splitlines()[0]))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ReadError("%s: top level is %s, expected a mapping" % (p.name, type(data).__name__))
    return data


def build(mdir, since, goal_ids):
    meta = load_yaml(mdir / "meta.yaml")
    vel = load_yaml(mdir / "improvement-velocity.yaml")
    out = {"since": since, "goal_filter": goal_ids is not None}
    missing = [n for n, d in (("meta.yaml", meta), ("improvement-velocity.yaml", vel)) if d is None]
    if missing:
        out.update(status="absent", missing=missing)
        return out
    entries = vel.get("entries") or []
    if not isinstance(entries, list):
        raise ReadError("improvement-velocity.yaml: entries is %s, expected a list"
                        % type(entries).__name__)
    in_window, dropped_by_goal, values, non_numeric = 0, 0, [], 0
    for e in entries:
        if not isinstance(e, dict):
            continue
        d = iso(e.get("date"))
        if not d or d < since:
            continue
        in_window += 1
        if goal_ids is not None and str(e.get("goal_id")) not in goal_ids:
            dropped_by_goal += 1
            continue
        v = number(e.get("learning_value"))
        if v is None:
            non_numeric += 1
            continue
        values.append(v)
    overall = number(meta.get("overall_imp_k")) or 0.0
    n_sess = meta.get("sessions_evaluated")
    n_sess = n_sess if isinstance(n_sess, int) and not isinstance(n_sess, bool) and n_sess >= 0 else 0
    out.update(entries_in_window=in_window, dropped_by_goal_filter=dropped_by_goal,
               non_numeric=non_numeric, session_entries=len(values),
               overall_imp_k=overall, sessions_evaluated=n_sess)
    if not values:
        out["status"] = "no-entries"
        return out
    session = round(sum(values) / len(values), 4)
    delta = round(session - overall, 4)
    out.update(
        status="ok",
        session_imp_k=session,
        delta=delta,
        direction="UP" if delta > THRESHOLD else "DOWN" if delta < -THRESHOLD else "flat",
        write={"overall_imp_k": round((overall * n_sess + session) / (n_sess + 1), 4),
               "last_session_imp_k": session,
               "sessions_evaluated": n_sess + 1})
    return out


def line(r):
    if r["status"] == "absent":
        return "META SESSION: %s not initialized; nothing to record" % ", ".join(r["missing"])
    head = "META SESSION: "
    filt = (", goal filter dropped %d" % r["dropped_by_goal_filter"]) if r["goal_filter"] else ""
    nn = (", %d non-numeric left out" % r["non_numeric"]) if r["non_numeric"] else ""
    if r["status"] == "no-entries":
        return (head + "no velocity entries for this session since %s (%d in window%s%s); "
                "nothing to record" % (r["since"], r["entries_in_window"], filt, nn))
    w = r["write"]
    return (head + "session imp@k %.4f over %d entries since %s%s%s; overall %.4f over %d "
            "sessions; delta %+.4f %s. Write overall_imp_k %.4f, last_session_imp_k %.4f, "
            "sessions_evaluated %d"
            % (r["session_imp_k"], r["session_entries"], r["since"], filt, nn,
               r["overall_imp_k"], r["sessions_evaluated"], r["delta"], r["direction"],
               w["overall_imp_k"], w["last_session_imp_k"], w["sessions_evaluated"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", required=True, help="WM session_start (ISO)")
    ap.add_argument("--goal-ids", help="comma-separated goal ids closed this session")
    ap.add_argument("--meta-dir", help="meta root (default: the configured meta path)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    since = iso(a.since)
    if not since:
        print("meta-session-impk: --since is not a timestamp: %r" % a.since, file=sys.stderr)
        return 2
    goal_ids = None
    if a.goal_ids is not None:
        goal_ids = {g.strip() for g in a.goal_ids.split(",") if g.strip()}
    try:
        r = build(meta_dir(a.meta_dir), since, goal_ids)
    except ReadError as e:
        print("meta-session-impk: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2) if a.json else line(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
