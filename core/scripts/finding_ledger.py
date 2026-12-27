"""finding_ledger -- content fingerprints for standing findings, and the
unchanged-since ledger that iteration-open reads (g-115-12270).

WHY THIS EXISTS. iteration-open prints every finding its batteries return as if it
were new. Most are not: the same lanes re-fire with the same content, and each entry
re-derives the same no-op by re-running the lane read-only and reading its JSON.
The goal's progress notes carry five agents' measurements on four boxes: about
50,000 tokens to dispose 17 findings at one entry, 8 of 9 findings unchanged at
another, 170,000 tokens between loop entry and the first claim at the tight zone.
The detail line carries counts only (`candidates=2`), so a reader cannot tell
"unchanged" from "same count, different members" without running the lane again.

THE SHAPE (g-115-12270). A lane's battery fingerprints what the lane reported (payload_fingerprint).
The reducer records a disposition against the fingerprint it READ (dispose), and the
next entry prints a finding whose fingerprint still matches that record as one
`UNCHANGED` line that carries the stored reason (classify). Detection stays whole:

  * the fingerprint covers the lane's WHOLE parsed payload, so a changed member set
    behind an equal count changes it. Only keys that move on every run of a healthy
    lane are left out of it (VOLATILE_KEYS, plus a lane's own `fp_ignore`). Forgetting
    to list a volatile key makes a finding print in full, never hides one; LISTING a
    key that carries a decision would hide a change, which is why every `fp_ignore`
    entry is accounted for in core/config/rationale/iteration-open-ledger.md (observed to
    move, or listed as a counter of the same kind as a key that did);
  * a finding with no fingerprint is never collapsed, so a battery that cannot
    fingerprint prints exactly what it printed before, and a lane whose findings must
    never read as settled opts out by name with `fp_off` (precheck-eval: its flags can
    mandate an action, guard-7335);
  * a record prints in full again once it is older than max_age_hours() OR has been
    printed collapsed for max_collapsed_runs() entries running. The second bound is
    guard-6142's cadence: open any finding skipped more than ~3 consecutive iterations
    even when its count has not moved, because an unchanged count is the signature of a
    defect nobody has read, and a no-op disposed every iteration decays from "already
    owned" into "never read". A fingerprint proves the content did not MOVE; it cannot
    prove the content was ever understood, so the periodic re-read stays;
  * a disposition attaches only to a finding the LAST report printed, never to a
    name typed from memory (dispose raises KeyError), and it needs a reason;
  * what that report printed and takes no record for is kept by name (`no_record`), so a
    disposition typed for it is told apart from a wrong name;
  * every fault in this module is the caller's to swallow. iteration-open fails
    open, so the worst outcome of a broken ledger is the behaviour that existed
    before it.

THE LEDGER FILE (g-115-12270) is one JSON document named by LEDGER_FILENAME and kept in the
agent's session directory, where the session manifest registers it. It is a keyed last-write-wins
state, not an append-only lifecycle record, so it is rewritten whole and atomically
(save) rather than appended to:

    {"schema": 1,
     "last_run": {"checked_at": "...", "findings": {"<stage>/<name>": {"fp": "...", "detail": "..."}},
                  "no_record": ["<stage>/<name>"]},
     "dispositions": {"<stage>/<name>": {"fp": "...", "disposed_at": "...", "reason": "...", "detail": "...",
                                         "entry": "<checked_at of the run it read>", "collapsed": 0}}}

`collapsed` counts the entries that printed the row as one UNCHANGED line; dispose() resets it.

REDUCER-SIDE ONLY (g-115-12270). The file is agent-wide state, so a worker Body neither reads nor
writes it (iteration-open's meter makes the same split). ledger_path() answers None
when the ledger is off: an explicit `off`, no agent, or a pytest run that did not opt
in with ITERATION_OPEN_LEDGER_PATH (a test must never write a live agent's ledger;
precedent: the PYTEST_CURRENT_TEST refusal in the daemon spawn chokepoints).
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

LEDGER_ENV = "ITERATION_OPEN_LEDGER_PATH"
MAX_AGE_ENV = "ITERATION_OPEN_LEDGER_MAX_AGE_H"
MAX_RUNS_ENV = "ITERATION_OPEN_LEDGER_MAX_RUNS"
LEDGER_FILENAME = "iteration-open-ledger.json"
SCHEMA_VERSION = 1

# A recorded no-op is re-opened after this long. Nothing measured picks 24: it caps
# how long a standing finding can go unread, the way the precheck-skill bound caps
# how long the residue can go unrun. Tunable per deployment through MAX_AGE_ENV.
DEFAULT_MAX_AGE_H = 24.0
# guard-6142's own number ("~3 consecutive iterations"), not a measured one: a disposition
# is shown collapsed for this many entries and then opened again. It is the bound that
# binds in active use; the hour bound above only matters when entries are far apart.
DEFAULT_MAX_RUNS = 3
_PRUNE_AFTER_DAYS = 7
_REASON_MAX = 400
_TS_FMT = "%Y-%m-%dT%H:%M:%S"

# Payload keys that differ on every run of a lane whose state has not changed. A
# fingerprint that included them would never match itself. Two kinds, both measured
# (two probe passes about two minutes apart on one box): the run's own clock and
# durations, and the AGES that grow with the clock. An age carries no decision of its
# own: the member that crossed a threshold shows up as a member or a flag, and both
# stay in the fingerprint. Anything else a lane varies on (a fleet-wide counter, a
# cached-reason suffix) belongs in that lane's `fp_ignore`, declared where the lane is
# registered and accounted for in core/config/rationale/iteration-open-ledger.md.
VOLATILE_KEYS = frozenset({
    "checked_at", "generated_at", "computed_at", "timestamp", "ts", "now",
    "elapsed_ms", "elapsed_s", "duration_ms", "took_ms", "run_id",
    "age_hours", "age_h", "claim_age_h", "oldest_claim_age_h", "open_hours",
    "post_age_hours",
})


def _canon(obj, drop):
    """A JSON-able copy with `drop` keys removed at every depth and every list put
    in a canonical order, so two payloads that mean the same compare equal."""
    if isinstance(obj, dict):
        return {k: _canon(v, drop) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))
                if k not in drop}
    if isinstance(obj, list):
        items = [_canon(x, drop) for x in obj]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False,
                                                        default=str))
    return obj


def payload_fingerprint(payload, ignore=()):
    """16 hex chars identifying everything a lane reported, minus keys that move on
    every run. Order of list members does not matter; their content does."""
    drop = VOLATILE_KEYS | frozenset(ignore or ())
    blob = json.dumps(_canon(payload, drop), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def lane_fingerprint(lane, payload):
    """The fingerprint a battery files for one lane's payload. A lane spec may carry
    `fp_view`, a function from the payload to the part of it that defines the finding
    (a payload that folds several independent checks, or lists the whole working set
    beside a verdict, moves whenever any of them does), and `fp_ignore`, key names left
    out at every depth of that view. A view hands back a payload of a shape it does not
    recognise WHOLE: an unfamiliar payload is fingerprinted entire, never narrowed on a
    guess. A lane carrying `fp_off` (a sentence saying why) is never fingerprinted: its
    findings print in full, as they did before the ledger, and answer None here."""
    if lane.get("fp_off"):
        return None
    view = lane.get("fp_view")
    return payload_fingerprint(view(payload) if view else payload, lane.get("fp_ignore", ()))


def finding_key(finding):
    """The name a reader types to dispose a finding: `<stage>/<name>`, exactly as
    iteration-open prints it."""
    return "%s/%s" % (finding.get("stage"), finding.get("name"))


def key_fingerprints(findings):
    """{key: fingerprint-or-None}. Two findings under one key fold into one
    fingerprint; if either lacks one the key has none (nothing collapses)."""
    grouped = {}
    for f in findings:
        grouped.setdefault(finding_key(f), []).append(f.get("fp") or None)
    out = {}
    for key, fps in grouped.items():
        if any(fp is None for fp in fps):
            out[key] = None
        elif len(fps) == 1:
            out[key] = fps[0]
        else:
            out[key] = hashlib.sha1("|".join(sorted(fps)).encode("utf-8")).hexdigest()[:16]
    return out


def max_age_hours(env=None):
    """The re-open bound in hours. A value that is not a positive number falls back
    to the default: a mistyped override must not turn the bound off."""
    raw = (os.environ if env is None else env).get(MAX_AGE_ENV)
    try:
        val = float(raw) if raw is not None and str(raw).strip() else DEFAULT_MAX_AGE_H
    except ValueError:
        return DEFAULT_MAX_AGE_H
    return val if val > 0 else DEFAULT_MAX_AGE_H


def max_collapsed_runs(env=None):
    """How many entries running may print one disposition collapsed. Like
    max_age_hours(), a value that is not a positive whole number falls back to the
    default: a mistyped override must not turn the bound off."""
    raw = (os.environ if env is None else env).get(MAX_RUNS_ENV)
    try:
        val = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_MAX_RUNS
    except ValueError:
        return DEFAULT_MAX_RUNS
    return val if val > 0 else DEFAULT_MAX_RUNS


def ledger_path(env=None):
    """Where the ledger lives, or None when it is off (see the module docstring)."""
    e = os.environ if env is None else env
    explicit = e.get(LEDGER_ENV)
    if explicit is not None:
        explicit = explicit.strip()
        return None if explicit.lower() in ("", "off", "none") else Path(explicit)
    if e.get("PYTEST_CURRENT_TEST"):
        return None
    agent = (e.get("MIND_AGENT") or "").strip()
    if not agent:
        return None
    from _paths import agent_state_dir
    return Path(agent_state_dir(agent)) / LEDGER_FILENAME


def _empty():
    return {"schema": SCHEMA_VERSION, "last_run": {"checked_at": None, "findings": {}},
            "dispositions": {}}


def load(path):
    """(doc, problem). A missing or empty file is an empty ledger with no problem.
    An unreadable one is an empty ledger plus a sentence for the caller to say out
    loud, so a broken ledger is never mistaken for a clean one."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty(), None
    except OSError as exc:
        return _empty(), "ledger unreadable (%s)" % type(exc).__name__
    if not raw.strip():
        return _empty(), None
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        return _empty(), "ledger unparseable (%s)" % type(exc).__name__
    if (not isinstance(doc, dict) or doc.get("schema") != SCHEMA_VERSION
            or not isinstance(doc.get("dispositions"), dict)):
        return _empty(), "ledger has an unknown shape (schema %r)" % (
            doc.get("schema") if isinstance(doc, dict) else type(doc).__name__)
    last = doc.get("last_run")
    if not isinstance(last, dict) or not isinstance(last.get("findings"), dict):
        doc["last_run"] = {"checked_at": None, "findings": {}}
    return doc, None


def save(path, doc):
    """Write beside the target and rename over it, so a reader never sees half a
    document and a failed write leaves the previous one in place."""
    p = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _parse(ts):
    try:
        return _dt.datetime.strptime(str(ts), _TS_FMT)
    except ValueError:
        return None


def classify(findings, doc, now=None, max_age_h=None, max_runs=None):
    """One verdict per finding, in order. `state` is:

      unchanged -- a disposition exists for this exact fingerprint and is inside both
                   bounds: print one row with the stored reason;
      changed   -- a disposition exists for this key but the content moved: print in
                   full, and show what it was dispositioned as;
      expired   -- same fingerprint, but a bound is spent (`why` is "age" or "runs"):
                   print in full;
      new       -- no record;
      no-fp     -- the battery supplied no fingerprint: print in full, always.
    """
    now = now or _dt.datetime.now()
    bound = max_age_hours() if max_age_h is None else max_age_h
    runs_bound = max_collapsed_runs() if max_runs is None else max_runs
    fps = key_fingerprints(findings)
    out = []
    for f in findings:
        key = finding_key(f)
        fp = fps.get(key)
        if fp is None:
            out.append({"state": "no-fp"})
            continue
        row = (doc.get("dispositions") or {}).get(key)
        if not isinstance(row, dict) or not row.get("fp"):
            out.append({"state": "new"})
            continue
        at = _parse(row.get("disposed_at"))
        age = None if at is None else (now - at).total_seconds() / 3600.0
        collapsed = row.get("collapsed")
        collapsed = collapsed if isinstance(collapsed, int) and collapsed > 0 else 0
        info = {"disposed_at": row.get("disposed_at"), "reason": row.get("reason", ""),
                "age_h": None if age is None else round(age, 1),
                "collapsed": collapsed, "max_runs": runs_bound}
        if row["fp"] != fp:
            info["state"] = "changed"
        elif age is None or age < 0 or age > bound:
            # An unreadable or future-dated stamp falls toward printing, never hiding.
            info["state"], info["why"] = "expired", "age"
        elif collapsed >= runs_bound:
            info["state"], info["why"] = "expired", "runs"
        else:
            info["state"] = "unchanged"
        out.append(info)
    return out


def record_run(doc, findings, checked_at, states=None, others=()):
    """Remember what this run printed, so `dispose` can attach to it, and charge each
    finding it printed collapsed one of its runs (`states` is classify()'s answer for the
    same findings). `others` names the rows it printed that are no open finding (blind, held,
    holding). Rows past _PRUNE_AFTER_DAYS are dropped here so the file cannot grow
    without bound."""
    fps = key_fingerprints(findings)
    bare = {k for k, fp in fps.items() if fp is None} | (set(others) - set(fps))
    detail = {}
    for f in findings:
        detail.setdefault(finding_key(f), str(f.get("detail", ""))[:300])
    doc["last_run"] = {
        "checked_at": checked_at,
        "findings": {k: {"fp": fp, "detail": detail.get(k, "")}
                     for k, fp in fps.items() if fp is not None},
        "no_record": sorted(bare),
    }
    now = _parse(checked_at) or _dt.datetime.now()
    keep = {}
    for key, row in (doc.get("dispositions") or {}).items():
        at = _parse(row.get("disposed_at")) if isinstance(row, dict) else None
        if at is not None and (now - at).total_seconds() <= _PRUNE_AFTER_DAYS * 86400:
            keep[key] = row
    doc["dispositions"] = keep
    # One run per KEY per entry, however many findings fold under it.
    charged = {finding_key(f) for f, st in zip(findings, states or ())
               if st.get("state") == "unchanged"}
    for key in charged:
        row = keep.get(key)
        if isinstance(row, dict):
            prior = row.get("collapsed")
            row["collapsed"] = (prior if isinstance(prior, int) and prior > 0 else 0) + 1


def meant(key, printed):
    """The one printed key that a typed one names for certain, or None: the key itself, the one it
    holds (a row pasted whole), or the one with its lane name (typed without the stage, or under
    another one). A similar spelling is no match: the reader copies what the caller prints, and a
    no-op under the wrong name would collapse a finding nobody read."""
    if key in printed:
        return key
    held = [p for p in printed if re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(p), key)]
    lane = key.rsplit("/", 1)[-1]
    hits = held or [p for p in printed if p.rsplit("/", 1)[-1] == lane]
    return hits[0] if len(hits) == 1 else None


def dispose(doc, key, reason, now=None):
    """Attach a no-op disposition to the fingerprint the last report printed for
    `key`. KeyError when that report did not print the key; ValueError when the
    reason is empty. Returns the stored row."""
    reason = re.sub(r"\s+", " ", str(reason or "")).strip()[:_REASON_MAX]
    if not reason:
        raise ValueError("a disposition needs a reason: it is what the next entry shows")
    seen = (doc.get("last_run") or {}).get("findings") or {}
    if key not in seen:
        raise KeyError(key)
    # `entry` names the run the fingerprint came from, so a reader can tell a disposition
    # that attached to the entry they read from one that attached to a later, unread one.
    row = {"fp": seen[key]["fp"], "disposed_at": (now or _dt.datetime.now()).strftime(_TS_FMT),
           "reason": reason, "detail": seen[key].get("detail", ""),
           "entry": (doc.get("last_run") or {}).get("checked_at"), "collapsed": 0}
    doc.setdefault("dispositions", {})[key] = row
    return row
