#!/usr/bin/env python3
"""felt-sense-ownership.py: apply the felt-sense check-in's Multi-Agent Safety Rule.

/felt-sense-checkin Phase 2 (out-of-cycle completions) and Phase 3 Gate 1
(unblocks) both decide, row by row, which goals this session may mutate. The
predicate is mechanical (claimed_by / claimed_by_sid / origin_signal /
last_modified / intended_agent against $MIND_AGENT and $MIND_SID), and the
skill used to have the model apply it to every row of a full-projection query
that can run to hundreds of records. This script applies it and prints:

  - the mandatory four-wide tally, with MUTABLE where the skill's line says
    mutated (the model replaces it with the count it actually closed),
  - the mandatory field-presence census line,
  - one line per mutable candidate (goal_id, asp_id, source, status, title).

What it does NOT decide, and the skill still asks the model to check before
any write: whether the goal's outcomes are satisfied, and whether a partner
wrote it in the last 5 minutes (world/changelog.jsonl). The script only says
which rows the ownership gates leave open.

Input: the JSON that `aspirations-query.sh ... --full` prints (a list of goal
records, or a dict holding one under goals/results/records). Repeat --input to
pass several queries; rows are de-duplicated on (source, goal id). An
unreadable or empty input exits 1: a scan that saw nothing must never print a
clean zero tally (guard-1715).

Branch order is the skill's, so each row lands in exactly one counter:
  1. claimed_by set and not $MIND_AGENT            -> partner
  2. phase 3 only: intended_agent names another agent -> partner
  3. $MIND_SID empty                                -> absent sid
  4. claimed_by is me, claimed_by_sid null           -> absent sid
  5. claimed_by is me, claimed_by_sid not mine       -> foreign sid
  6. claimed_by null, claimed_by_sid set, not mine   -> foreign sid
  7. origin_signal chat-goal:, last_modified absent,
     unparseable or under 24 h old                   -> partner
  8. otherwise (claimed_by null, or name and sid mine) -> mutable

--grants (phase 3 only) adds Step 3.0's RULE-axis read: the standing-grant
table is read once (grant_use.grant_rows) and each mutable row is listed with
the grants that may retire its reason. It reports candidates and never
decides; see grant_candidates().

--signals (phase 3 only) reads Gates 2-3.5's three block signals per mutable
row (blocked_by, blocker_ref, defer_reason) through
blocked-signal-resolution-check.py's own normalizers and goal index, and
prints one SIGNALS line per row ending in the gate it settles; see
signal_verdict(). An unread goal index exits 1 and prints no row verdict.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHAT_HOLD = timedelta(hours=24)  # stranded-claim-sweep.py INTERACTIVE_HOLD_MINUTES (1440)
POOL_INTENDED = ("", "either", "any")
STR_CAP = 600
PROJECTED = ("asp_id", "source", "status", "title", "claimed_by", "claimed_by_sid", "claimed_at",
             "executed_by", "executed_by_sid", "outcome_note", "verification", "defer_reason",
             "blocked_by", "blocker_ref", "intended_agent", "origin_signal", "last_modified")


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _parse_ts(v):
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip().replace("Z", "+00:00")
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(timezone.utc).replace(tzinfo=None)
    return t


def load_rows(text: str):
    """Goal dicts from one query's output, or None when nothing parseable."""
    if not text or not text.strip():
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict):
        for key in ("goals", "results", "records"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            return None
    if not isinstance(payload, list):
        return None
    return [r for r in payload if isinstance(r, dict)]


def goal_id(row) -> str:
    return str(row.get("goal_id") or row.get("id") or "")


def classify(row, agent: str, sid: str, now: datetime, phase: int) -> str:
    """One of mutable / foreign_sid / absent_sid / partner, in the skill's order.

    Measured evidence behind the less obvious branches, moved here from the
    skill's pseudocode (2026-12-18) so it sits beside the code it explains:

    - Name alone is not ownership (g-115-5147): under the Mind/Body split one
      agent runs several sessions. The same 32 records counted from two sessions
      minutes apart gave foreign=13/13 (reducer) and foreign=0/17 (holding Body).
    - Absent claimed_by_sid fails closed, and so does an empty $MIND_SID: a
      legacy claim is indistinguishable from a live peer-Body claim from outside
      that session. At fix time 15 of 32 in-progress goals (47%) had no sid.
    - A null name beside a foreign sid is a claim (2026-08-19, echo, own-cloud,
      pending+agent query): 11 rows carried claimed_by_sid and 2 had no
      claimed_by (g-326-281, sid 0a35f258; g-335-1264, sid 2d2bbb96); on both,
      executed_by_sid == claimed_by_sid. This is not the terminal-clear path in
      aspirations.py, which pops claimed_by, claimed_at and claimed_by_sid
      together; which writer produces this state is unmeasured. Counted as
      foreign sid so the tally stays four-wide.
    - chat-goal rows carry no claim, so the claim tests cannot see an
      interactive seat's live work; stranded-claim-sweep.py holds them 24 h from
      last_modified (INTERACTIVE_HOLD_MINUTES, rb-102703@ayoai-mind), and keeps a
      row whose last_modified is absent or unparseable (g-391-201, 2026-12-15).
      Counted as partner.
    - Phase 3 only: a goal routed to one named partner (intended_agent; either
      is a pool) is that partner's work whether or not it is claimed.
    """
    name = None if _blank(row.get("claimed_by")) else str(row["claimed_by"]).strip()
    rsid = None if _blank(row.get("claimed_by_sid")) else str(row["claimed_by_sid"]).strip()
    if name is not None and name != agent:
        return "partner"
    if phase == 3:
        intended = row.get("intended_agent")
        intended = "" if _blank(intended) else str(intended).strip()
        if intended.lower() not in POOL_INTENDED and intended != agent:
            return "partner"
    if not sid:
        return "absent_sid"
    if name == agent:
        if rsid is None:
            return "absent_sid"
        if rsid != sid:
            return "foreign_sid"
    if name is None and rsid is not None and rsid != sid:
        return "foreign_sid"
    origin = row.get("origin_signal")
    if isinstance(origin, str) and origin.startswith("chat-goal:"):
        lm = _parse_ts(row.get("last_modified"))
        if lm is None or now - lm < CHAT_HOLD:
            return "partner"
    return "mutable"


def run(rows, agent: str, sid: str, now: datetime, phase: int) -> dict:
    seen, uniq = set(), []
    for r in rows:
        key = (str(r.get("source") or ""), goal_id(r))
        if key[1] and key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    counts = {"mutable": 0, "foreign_sid": 0, "absent_sid": 0, "partner": 0}
    mutable = []
    census = {"claimed_by": 0, "claimed_by_sid": 0, "name_less_sid": 0}
    for r in uniq:
        has_name = not _blank(r.get("claimed_by"))
        has_sid = not _blank(r.get("claimed_by_sid"))
        census["claimed_by"] += has_name
        census["claimed_by_sid"] += has_sid
        census["name_less_sid"] += has_sid and not has_name
        verdict = classify(r, agent, sid, now, phase)
        counts[verdict] += 1
        if verdict == "mutable":
            mutable.append(r)
    return {"n": len(uniq), "counts": counts, "census": census, "mutable": mutable}


def tally_line(res: dict) -> str:
    c, n = res["counts"], res["n"]
    return (f"{n} candidates — {c['mutable']} MUTABLE, {c['foreign_sid']} skipped (foreign sid), "
            f"{c['absent_sid']} skipped (absent sid), {c['partner']} skipped (partner)")


def fields_line(res: dict) -> str:
    z, n = res["census"], res["n"]
    return (f"  fields: claimed_by {z['claimed_by']}/{n}, claimed_by_sid {z['claimed_by_sid']}/{n}, "
            f"name-less-sid {z['name_less_sid']}")


def project(row) -> dict:
    """The fields the skill's later checks read, long strings capped. A record
    can carry 200k+ characters of notes; the model asks for the full record by
    id (aspirations-query.sh --goal-field id <id> --full) when it needs more."""
    out = {"goal_id": goal_id(row)}
    for k in PROJECTED:
        if k in row and row[k] not in (None, "", [], {}):
            v = row[k]
            if isinstance(v, str) and len(v) > STR_CAP:
                v = v[:STR_CAP] + f"…[+{len(v) - STR_CAP} chars]"
            elif not isinstance(v, str):
                enc = json.dumps(v, default=str)
                if len(enc) > STR_CAP:
                    v = enc[:STR_CAP] + f"…[+{len(enc) - STR_CAP} chars]"
            out[k] = v
    return out


def render(res: dict) -> str:
    lines = [tally_line(res), fields_line(res)]
    for r in res["mutable"]:
        title = str(r.get("title") or "").replace("\n", " ")[:120]
        ex = "" if _blank(r.get("executed_by")) else f" executed_by={r['executed_by']}"
        lines.append(f"MUTABLE {goal_id(r)} asp={r.get('asp_id', '')} source={r.get('source', '')} "
                     f"status={r.get('status', '')}{ex} {title}")
    return "\n".join(lines)


# --- Step 3.0: the RULE axis (--grants) -----------------------------------
# reclaim-routed-work.md rule 4 asks a grant to name the defer_reason text or
# user_leg_scope token it retires. These three tests look for exactly that and
# REPORT what they find; the model judges each candidate. Nothing here clears a
# defer or drops `user`: removing the human is the one-way door that rule warns
# a fuzzy match must never open.
MAX_CANDIDATES = 3
MIN_SHARED = 2
QUOTE_MIN_WORDS = 3
# One pattern per delimiter, each scanned alone: a cell can nest single-quoted
# sentences inside a double-quoted one, and a single alternation would eat them.
_QUOTES = (re.compile(r"(?<![\w])'([^'\n]{6,240})'(?![\w])"), re.compile(r'"([^"\n]{6,240})"'),
           re.compile(r"“([^”\n]{6,240})”"), re.compile(r"`([^`\n]{6,240})`"))
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"a", "an", "and", "any", "are", "as", "at", "be", "been", "but", "by", "can", "cannot",
                   "do", "does", "for", "from", "has", "have", "if", "in", "into", "is", "it", "its", "no",
                   "not", "of", "on", "or", "so", "that", "the", "their", "then", "there", "this", "to",
                   "was", "were", "when", "which", "while", "who", "will", "with", "without", "must", "may",
                   "now", "only", "still", "all", "one", "two", "goal", "goals", "user", "agent", "grant",
                   "grants", "reason", "defer", "blocked", "blocker", "until"})
_REF_SKIP = ("created_at", "state_hash", "external_id")


def _norm(text: str) -> str:
    return " ".join(_WORD.findall(str(text).replace("**", "").lower()))


def _tokens(text: str) -> set:
    return {t for t in _WORD.findall(str(text).lower()) if len(t) >= 3 and not t.isdigit() and t not in _STOP}


def _quotes(cell: str) -> list:
    out = []
    for pat in _QUOTES:
        for m in pat.finditer(cell):
            phrase = _norm(m.group(1))
            if len(phrase.split()) >= QUOTE_MIN_WORDS:
                out.append(phrase)
    return out


def _as_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        return " ".join(_as_text(x) for k, x in v.items() if k not in _REF_SKIP)
    if isinstance(v, (list, tuple)):
        return " ".join(_as_text(x) for x in v)
    return str(v)


def conditions(row) -> list:
    """[(label, text)]: the recorded reason, then one entry per part of an
    `a+b+c` external_id, since a grant may retire one part and leave the rest
    (guard-1540). A single external_id folds into the reason text."""
    ref = row.get("blocker_ref")
    ext = str(ref.get("external_id") or "") if isinstance(ref, dict) else ""
    parts = [p.strip() for p in ext.split("+") if p.strip()]
    reason = " ".join(t for t in (_as_text(row.get("defer_reason")), _as_text(row.get("blocked_by")),
                                  _as_text(ref), "" if len(parts) > 1 else ext) if t.strip())
    out = [("reason", reason)] if reason.strip() else []
    if len(parts) > 1:
        out += [(p, p) for p in parts]
    return out


def _scope_predicate():
    """audit-user-to-agent.py's head and retires-clause readers: the one place
    that says how a grant keys a user_leg_scope token (g-115-349, guard-5470)."""
    spec = importlib.util.spec_from_file_location(
        "_audit_user_to_agent_for_grants", Path(__file__).resolve().parent / "audit-user-to-agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._scope_head, mod._retired_scopes


def grant_candidates(rows, grants: dict) -> list:
    """Per row: [{goal_id, conditions: [{condition, candidates, more}]}].

    A candidate comes from one of three tests, strongest first:
      quote  a phrase of 3+ words quoted in the grant's scope cell appears in
             the condition text (grant-009 quotes the defer_reason it retires)
      scope  the row's user_leg_scope is in the grant's declarative head or its
             "retires ... user_leg_scope token" clause, as the drop lane keys it
      words  2+ shared tokens that few grants carry (document frequency at most
             a fifth of the table), scored by 1/df; listed only when neither
             stronger test found a grant for that condition
    Only the scope cell is read: the verbatim-quote column holds the owner's
    words, not what the grant retires.
    """
    gtok = {gid: _tokens(cell) for gid, cell in grants.items()}
    gquote = {gid: _quotes(cell) for gid, cell in grants.items()}
    df = {}
    for toks in gtok.values():
        for t in toks:
            df[t] = df.get(t, 0) + 1
    cap = max(2, len(grants) // 5)
    scope_fns = None
    out = []
    for row in rows:
        scope = row.get("user_leg_scope")
        scope = scope.strip() if isinstance(scope, str) else ""
        conds, parts = [], conditions(row)
        if scope and not any(label == "reason" for label, _ in parts):
            parts.insert(0, ("reason", ""))  # a declared leg can key a grant with no reason text
        for label, text in parts:
            ntext = f" {_norm(text)} "
            ctoks = {t for t in _tokens(text) if df.get(t, 0) <= cap}
            found = []
            for gid, cell in grants.items():
                quote = next((q for q in gquote[gid] if f" {q} " in ntext), None)
                if quote:
                    found.append((0, 0.0, gid, "quote", quote))
                    continue
                if scope and label == "reason":
                    if scope_fns is None:
                        scope_fns = _scope_predicate()
                    head, retired = scope_fns[0](cell), scope_fns[1](cell)
                    if re.search(rf"(?<![\w-]){re.escape(scope)}(?![\w-])", head, re.IGNORECASE) or scope in retired:
                        found.append((1, 0.0, gid, "scope", scope))
                        continue
                shared = sorted(ctoks & gtok[gid], key=lambda t: (df[t], t))
                if len(shared) >= MIN_SHARED:
                    found.append((2, -sum(1 / df[t] for t in shared), gid, "words", ", ".join(shared[:6])))
            if any(f[0] < 2 for f in found):
                found = [f for f in found if f[0] < 2]
            found.sort(key=lambda f: (f[0], f[1], f[2]))
            conds.append({"condition": label,
                          "candidates": [{"grant": f[2], "via": f[3], "evidence": f[4],
                                          "head": " ".join(grants[f[2]].replace("**", "").split())[:90]}
                                         for f in found[:MAX_CANDIDATES]],
                          "more": max(0, len(found) - MAX_CANDIDATES)})
        out.append({"goal_id": goal_id(row), "conditions": conds})
    return out


def render_grants(matches: list, n_grants: int) -> str:
    lines = [f"grants: {n_grants} read; candidates only - judge each, never clear on a match"]
    for m in matches:
        if not m["conditions"]:
            lines.append(f"GRANTS {m['goal_id']}: no recorded reason to match")
        for c in m["conditions"]:
            tag = f"{m['goal_id']} [{c['condition']}]"
            if not c["candidates"]:
                lines.append(f"GRANTS {tag}: none of {n_grants} grants")
            for k in c["candidates"]:
                ev = {"quote": f'quotes "{k["evidence"]}"', "scope": f"keys user_leg_scope {k['evidence']}",
                      "words": f"shares {k['evidence']}"}[k["via"]]
                lines.append(f"GRANTS {tag}: {k['grant']} {ev} | {k['head']}")
            if c["more"]:
                lines.append(f"GRANTS {tag}: +{c['more']} more")
    return "\n".join(lines)


def load_grants(world_dir):
    """(grants, None) or (None, why). A table that parsed to zero rows is refused
    too: 'none of 0 grants' would read as a clean RULE axis (guard-1715)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import grant_use

    grants = grant_use.grant_rows(world_dir)
    if grants is None:
        return None, "conventions/capability-routing.md unreadable or no world directory"
    if not grants:
        return None, "conventions/capability-routing.md holds no grant rows under '## Standing User Grants'"
    return grants, None


# --- Gates 2-3.5: the three block signals (--signals) ----------------------
# blocked-signal-resolution-check.py (precheck 0.5b.12) owns the normalizers of
# both polymorphic fields and the referent lookup; this lane imports them and
# its goal index rather than keeping a copy (guard-547). It adds one reading on
# top, the felt-sense Gate 3: a non-empty blocker_ref dict with no `type` is
# UNREADABLE whatever the checker concluded. It never changes a checker verdict
# toward clear.
_LIVE_BASES = ("unresolved", "dangling")


def _checker():
    spec = importlib.util.spec_from_file_location(
        "_blocked_signal_check_for_signals", Path(__file__).resolve().parent / "blocked-signal-resolution-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_signal_index(chk):
    """(index, None) or (None, why), from the checker's own readers: both live
    queues plus the archive, and the fleet pending-question index. A failed live
    read exits inside the checker (guard-383); it is caught and refused here, as
    is an empty index, since every referent would then read as missing."""
    try:
        _goals, goal_index, archive_failed = chk.load_goal_index()
        pq_index, pq_missing = chk._load_pq_index()
    except SystemExit:
        return None, "goal store read failed (the checker's reason is on stderr)"
    except Exception as e:  # noqa: BLE001 - any reader failure is an unread index
        return None, f"goal index read raised {type(e).__name__}: {e}"
    if not goal_index:
        return None, "goal index empty (no live or archived goal read)"
    return {"goals": goal_index, "pq": pq_index, "pq_complete": not pq_missing,
            "archive_failed": list(archive_failed)}, None


def signal_verdict(row, idx: dict, chk, now: datetime) -> dict:
    """One mutable row's three signals and the gate they settle, first match:
      NO SIGNAL         none of the three is set (reason-less-blocked-check's population)
      KEEP BLOCKED      a blocked_by id not terminal, or a blocker_ref live or dangling (Gate 2)
      UNREADABLE        blocker_ref an untyped non-empty dict, another type, or undecidable (Gate 3)
      RE-PROBE PREMISE  blocker_ref cleared only by its TTL (Gate 3.5), or a defer_reason is set
      CANDIDATE         every signal clear on a terminal referent and no defer_reason
    An empty blocker_ref dict counts as absent (Gate 3: clear when absent or empty)."""
    br = row.get("blocker_ref")
    if isinstance(br, dict) and not br:
        br = None
    defer = row.get("defer_reason")
    defer = "" if _blank(defer) else (defer if isinstance(defer, str) else json.dumps(defer, default=str)).strip()
    e = chk._classify(dict(row, status="blocked", blocker_ref=br), idx["goals"], idx["pq"], now, idx["pq_complete"])
    checker_verdict = None
    if e is None:
        bb_txt, br_txt, bb_live, kind, basis, resolved = "none", "none", False, "none", "no_blocker_ref", True
    else:
        st = e["blocked_by_status"]
        dangling = [b for b, v in st.items() if v == "NOT-FOUND" and not chk._cross_world_ref(b)]
        live = [b for b, v in st.items() if v not in chk.GOAL_TERMINAL_STATUSES]
        word = "none" if not st else "dangling" if dangling else "live" if live else "resolved"
        bb_txt = word if not st else f"{word}({', '.join(f'{b} {v}' for b, v in st.items())})"
        bb_live = bool(live)
        kind, basis, resolved = e["blocker_ref_kind"], e["resolution_basis"], e["blocker_ref_resolved"]
        if kind == "none":
            br_txt = "none"
        elif basis == "ttl_expired":
            br_txt = "expired(ttl)"
        elif resolved:
            br_txt = f"resolved({basis})"
        elif resolved is False or basis == "dangling":
            br_txt = f"{'dangling' if basis == 'dangling' else 'live'}({basis})"
        else:
            br_txt = f"undecidable({basis})"
        checker_verdict = e["verdict"]
    untyped = kind == "other" or (isinstance(br, dict) and not br.get("type"))
    if kind == "dict" and untyped:
        br_txt += " untyped"
    if e is None and not defer:
        verdict, gate = "NO SIGNAL (reason-less-blocked-check's population)", "none"
    elif bb_live or (kind != "none" and (resolved is False or basis in _LIVE_BASES)):
        verdict, gate = "KEEP BLOCKED (Gate 2)", "2"
    elif untyped or resolved is None:
        verdict, gate = "UNREADABLE, skip (Gate 3)", "3"
    elif basis == "ttl_expired":
        verdict, gate = "RE-PROBE PREMISE (Gate 3.5: ttl_expired)", "3.5"
    elif defer:
        verdict, gate = "RE-PROBE PREMISE (defer_reason)", "defer"
    else:
        verdict, gate = "CANDIDATE", "clear"
    # A new report row, never a goal write: the goal's own fields are not touched.
    return {"goal_id": goal_id(row), "blocked_by": bb_txt, "blocker_ref": br_txt,
            "defer_reason": defer[:80] or None, "basis": basis, "checker_verdict": checker_verdict,
            "verdict": verdict, "gate": gate}


def render_signals(rows: list, idx: dict) -> str:
    n = len(idx["goals"])
    lines = [f"signals: {len(rows)} mutable rows against {n} goals; pq corpus "
             f"{'complete' if idx['pq_complete'] else 'INCOMPLETE'}; archive "
             f"{'read' if not idx['archive_failed'] else 'UNREAD for ' + ','.join(idx['archive_failed'])}"]
    for r in rows:
        dr = "none" if not r["defer_reason"] else f"set({r['defer_reason']})"
        lines.append(f"SIGNALS {r['goal_id']}: blocked_by={r['blocked_by']} blocker_ref={r['blocker_ref']} "
                     f"defer_reason={dr} -> {r['verdict']}")
    return "\n".join(lines)


def selftest() -> int:
    now = datetime(2026, 12, 18, 12, 0, 0)
    old = "2026-12-16T00:00:00"
    fresh = "2026-12-18T06:00:00"
    rows = [
        {"id": "g-1", "source": "world", "claimed_by": "bravo"},                     # partner
        {"id": "g-2", "source": "world", "claimed_by": "me", "claimed_by_sid": "S"},  # mutable
        {"id": "g-3", "source": "world", "claimed_by": "me"},                        # absent sid
        {"id": "g-4", "source": "world", "claimed_by": "me", "claimed_by_sid": "T"},  # foreign sid
        {"id": "g-5", "source": "world", "claimed_by_sid": "T"},                     # foreign sid
        {"id": "g-6", "source": "world", "origin_signal": "chat-goal:x", "last_modified": fresh},
        {"id": "g-7", "source": "world", "origin_signal": "chat-goal:x", "last_modified": old},
        {"id": "g-8", "source": "world", "origin_signal": "chat-goal:x"},            # partner
        {"id": "g-9", "source": "world"},                                            # mutable
        {"id": "g-9", "source": "world"},                                            # duplicate
        {"id": "g-10", "source": "world", "intended_agent": "foxtrot"},              # mutable in phase 2
    ]
    r2 = run(rows, "me", "S", now, 2)
    assert r2["n"] == 10, r2
    assert r2["counts"] == {"mutable": 4, "foreign_sid": 2, "absent_sid": 1, "partner": 3}, r2
    assert [goal_id(r) for r in r2["mutable"]] == ["g-2", "g-7", "g-9", "g-10"], r2
    assert r2["census"] == {"claimed_by": 4, "claimed_by_sid": 3, "name_less_sid": 1}, r2
    r3 = run(rows, "me", "S", now, 3)
    assert r3["counts"]["partner"] == 4 and r3["counts"]["mutable"] == 3, r3
    r_nosid = run(rows, "me", "", now, 2)
    assert r_nosid["counts"]["mutable"] == 0, r_nosid
    assert load_rows("") is None and load_rows("not json") is None
    assert load_rows('{"goals": [{"id": "a"}]}') == [{"id": "a"}]
    print("felt-sense-ownership selftest: OK")
    return 0


def main(argv=None, index_loader=None) -> int:
    """index_loader (tests): replaces load_signal_index, taking the checker module."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", action="append", default=[], help="query output file (repeatable); '-' = stdin")
    ap.add_argument("--phase", type=int, choices=(2, 3), default=2)
    ap.add_argument("--agent", default=None, help="default $MIND_AGENT")
    ap.add_argument("--sid", default=None, help="default $MIND_SID")
    ap.add_argument("--now", default=None, help="naive UTC ISO time (tests)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--grants", action="store_true", help="phase 3: list standing-grant candidates per mutable row")
    ap.add_argument("--signals", action="store_true",
                    help="phase 3: read each mutable row's three block signals (Gates 2-3.5)")
    ap.add_argument("--world-dir", default=None, help="world holding conventions/ (default: the resolved world)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    for flag in ("grants", "signals"):
        if getattr(a, flag) and a.phase != 3:
            print(f"felt-sense-ownership: --{flag} is a phase 3 lane", file=sys.stderr)
            return 2
    agent = (a.agent if a.agent is not None else os.environ.get("MIND_AGENT", "")).strip()
    sid = (a.sid if a.sid is not None else os.environ.get("MIND_SID", "")).strip()
    now = _parse_ts(a.now) if a.now else datetime.now(timezone.utc).replace(tzinfo=None)
    if now is None:
        print("felt-sense-ownership: --now is not an ISO time", file=sys.stderr)
        return 2
    inputs = a.input or ["-"]
    rows = []
    for path in inputs:
        try:
            text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
        except OSError as e:
            print(f"felt-sense-ownership: cannot read {path}: {e}", file=sys.stderr)
            return 1
        got = load_rows(text)
        if got is None:
            print(f"felt-sense-ownership: {path} held no goal list ({len(text)} bytes); "
                  "an unread scan is not a clean one", file=sys.stderr)
            return 1
        rows.extend(got)
    res = run(rows, agent, sid, now, a.phase)
    grants = why = matches = None
    if a.grants:
        grants, why = load_grants(Path(a.world_dir) if a.world_dir else None)
        if grants is not None:
            matches = grant_candidates(res["mutable"], grants)
    sig = sig_why = None
    if a.signals:
        chk = _checker()
        idx, sig_why = (index_loader or load_signal_index)(chk)
        if idx is not None:
            sig = (idx, [signal_verdict(r, idx, chk, now) for r in res["mutable"]])
    if a.json:
        doc = {"tally": tally_line(res), "fields": fields_line(res),
               "n": res["n"], "counts": res["counts"], "census": res["census"],
               "agent": agent, "sid_set": bool(sid), "phase": a.phase,
               "mutable": [project(r) for r in res["mutable"]]}
        if a.grants:
            doc["grants"] = ({"error": why} if grants is None
                             else {"read": len(grants), "goals": matches})
        if a.signals:
            doc["signals"] = ({"error": sig_why} if sig is None else
                              {"goals_indexed": len(sig[0]["goals"]), "pq_complete": sig[0]["pq_complete"],
                               "archive_failed": sig[0]["archive_failed"], "rows": sig[1]})
        print(json.dumps(doc, indent=1, default=str))
    else:
        print(render(res))
        if a.grants:
            print(f"grants: UNREADABLE ({why})" if grants is None else render_grants(matches, len(grants)))
        if a.signals:
            print(f"signals: UNREADABLE ({sig_why})" if sig is None else render_signals(sig[1], sig[0]))
    if a.grants and grants is None:
        print(f"felt-sense-ownership: grants: UNREADABLE ({why}); the RULE axis is unchecked, not clear",
              file=sys.stderr)
    if a.signals and sig is None:
        print(f"felt-sense-ownership: signals: UNREADABLE ({sig_why}); no row is a candidate", file=sys.stderr)
    if (a.grants and grants is None) or (a.signals and sig is None):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
