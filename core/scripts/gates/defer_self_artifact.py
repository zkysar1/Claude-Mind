"""Defer self-artifact check — does a defer wait on the goal's OWN unlanded work?
(g-353-109)

THE HOLE. Every written-record gate that routes work away asks one question —
"is this being handed to a HUMAN?" (participants:[user] and defer_reason through
capability-gate, outbound email through /notify-user Step 1.5). A defer that hands
the work to NOBODY — to an impersonal "external signal" — passes all of them and
freezes the goal anyway. Measured 2026-09-15 on the g-373-12 defer:
capability-gate.py returned would_block=False at intended-participants agent AND
hybrid, True only at user, although its own matcher had extracted
merge/commit/branch (14 matches). That refusal is conditioned on the routing
TARGET, never on the ACTION.

THE CANONICAL INCIDENT (g-373-12, HIGH). A `precondition_unmet:` defer read
"PR #528 ... is open and unmerged ... Neither gate is agent-clearable right now:
the merge is the named external signal." PR #528 was the goal's OWN artifact
(head branch g-373-12-finding-through-vessel), open, non-draft, mergeable and
clean into its integration branch with no required checks. The only actor that
would ever merge it was the goal's own execution — which the defer suspended.
A deadlock by construction: every re-probe correctly answered "still unmerged".

WHAT THIS REFUSES (g-353-109 outcome 1). A defer is refused when BOTH hold, in
the defer's own clause:

  OWNERSHIP  the clause names an artifact that is this goal's own, by one of:
     lane 1  an artifact token carrying the goal id IN THE DEFER — a branch
             (named as one: "branch g-373-12-x", or path-shaped "fix/g-373-12-x")
             or a conventional-commit scope ("fix(g-373-12):");
     lane 2  a PR number or commit sha that THE GOAL'S OWN RECORD binds, inside
             one clause, to such a token. The canonical incident needs this lane:
             its defer says only "PR #528"; the goal's progress_note said
             "PR #528 open (<repo>, base dev, branch g-373-12-finding-through-vessel,
             commit c8c0a23)".
  UNLANDED   the same clause says that artifact has NOT landed: open, unmerged,
             not yet merged/deployed/on main, to be merged, awaiting merge, draft.
             A `precondition_unmet:` defer states its gate first, so there a PR is
             also unlanded when its merge is a predicate id in the leading id list
             ("precondition_unmet:pr1014-merged"), or when the first clause names
             it, the record stores its merge as a pr_merged precondition, and the
             clause does not say it merged. g-374-2365 waited 9 days on that
             text and its own draft PR 1014 (2026-11-28).
             The gate clause also reads a copular landing state as the awaited
             one: under `precondition_unmet:` "the PR for branch X exists and is
             merged to origin/dev" says what must become true, as "until X is
             merged" does (g-378-19547: g-398-07 sat behind that wording from
             2026-12-21T15:06Z). History carries its evidence after the landing
             word (a sha, a date or time, a run result) and a bare past tense
             ("PR #523 merged 4bf785a4") has no copula, so both still pass.
             Residual, by design: a bare past tense or a finite verb ("PR 12
             merged", "PR 12 merges into dev") reads as history or as a seat's
             act, so it is not refused.

WHY BOTH, MEASURED — the goal filing called the ownership match alone
"zero-judgement, no false-positive surface". That was falsified on the live
corpus before this shipped (2026-09-26: 110 non-terminal deferred goals,
110 carrying a structured prefix). Ownership alone refused 7, and all 7 were
correct defers:
  * 4 of 7 were "<goal-id>-<slug>" tokens used as progress_note MARKERS and
    verification.preconditions PREDICATE ids (g-370-63-dev-row-window). The same
    naming convention that makes a branch self-identifying names every marker,
    so a token only counts when an artifact noun governs it (lane 1's "named as
    one" rule), it is path-shaped, or it is a conventional-commit scope.
  * 3 of 7 named their own PR while RECOUNTING that it had already landed
    ("PR #523 merged 4bf785a4, deploy run ... success") and waited on something
    genuinely external (a launch, customer sessions, a window). A well-written
    defer cites its own shipped artifact as provenance — the guard-3882
    gradient again. The UNLANDED clause test separates the deadlock ("PR #528 is
    open and unmerged") from provenance ("PR #523 merged").

WHY NO LOOKUP. Resolving "PR #528" through the code host would need the repo
(absent from the defer), credentials and a network round-trip at write time — a
new failure mode inside a durable-write path. The goal record already carries
the binding, offline and deterministic.

DESIGN CONSTRAINTS, inherited from the sibling gates rather than rediscovered:

1. Trigger on the FIELD, never on `is_narrative_defer`: that predicate is False
   for every STRUCTURED_DEFER_PREFIXES value, and every live defer measured
   above carried one — the canonical defer included (`precondition_unmet:`).
2. One override — `--force-defer` / `X-Mind-Force-Defer`, the same one the
   capability and routing-target gates honour. A private bypass teaches callers
   to reach for whichever is nearest.
3. No Layer-D auto-filing. The goal already owns the work; an "Unblock:" goal
   for its own artifact would duplicate it at HIGH (guard-3505's cost).
4. Clause-scoped: a clause ends at a sentence terminator (an ellipsis is NOT
   one — quoted defers elide with "...") or a blank line, and lane 2's binding
   spans at most BIND_WINDOW characters. Wider matching lets an unrelated
   sentence decide (the lane-A lesson in the defer-routing-target registry row).
5. Decision before prose (guard-3803); every failure path is a no-op ALLOW
   (guard-142). No env reads and no paths: the caller passes the record in.

THE GRANT-VERB QUESTION (g-353-109 outcome 4) — decided: ADVISE, never refuse.
When the defer's text names a standing-grant action (merge / push / deploy /
release / roll back) and cites no probe, append an advisory asking WHY NOT NOW.
Refusing on the verb was rejected: guard-3882's gradient — the best-probed
defers quote command output, which is where those verbs live, so a verb refusal
lands hardest on the most diligent authors. Refusing on "verb without probe"
was rejected too: whether a probe is cited is a PROSE judgement, and a prose
refusal is the guard-1470 false-positive shape. The advisory inverts the
gradient the right way — a cited probe silences it — and costs nothing to
ignore. Measured on the same 110 with the shipped predicate: it advises on 11
(10%); the ownership-only draft advised on 9 (g-353-109 sweeps). The
probe-citation vocabulary is imported from gates.defer_routing_target, so the
two gates cannot disagree about what counts as a probe.

THE STORED-WAIT TWIN (g-370-12187). A defer is one door to a wait nobody can clear;
verification.preconditions is the other, and evaluate_precondition() is this module's
test applied to it. g-374-2064 stored a pr_merged wait on its OWN pull request: the
selector withholds a goal whose stored wait is unmet, so when the seat opened the merge
turn no Body could claim the goal, and the turn ended unstarted (2026-12-08T08:27Z).
Same ownership lanes, same fail-open; no UNLANDED clause, because a pr_merged or
pr_ready wait IS the statement that the PR has not landed. Two writers call it, so
the daemon and the CLI cannot disagree: Layer 0e of the daemon update_goal (a
verification write) and goal-precondition-set.py.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import goal_id_patterns  # : single source for the goal-id grammar (ONE SEQUENCE fragment, guard-1161); reachable via the same core/scripts sys.path entry the daemon and the blocker-create CLI wrapper install (rb-3868)

__all__ = [
    "evaluate",
    "evaluate_precondition",
    "landing_prs",
    "own_artifact_tokens",
    "external_refs",
    "record_bindings",
    "REFUSAL_PREFIX",
    "ADVISORY_PREFIX",
    "PRECONDITION_REFUSAL_PREFIX",
    "NARRATIVE_FIELDS",
    "BIND_WINDOW",
]

REFUSAL_PREFIX = "[defer-self-artifact] REFUSED"
ADVISORY_PREFIX = "[defer-self-artifact] ADVISORY"
PRECONDITION_REFUSAL_PREFIX = "[precondition-self-artifact] REFUSED"

# The goal's own account of its work. Enumerated, not "every string field":
# verification criteria and titles describe what SHOULD exist, not what did.
NARRATIVE_FIELDS = ("progress_note", "outcome_note", "outcome_notes", "description")
BIND_WINDOW = 160

# The sequence is a growing counter, so it carries no upper bound (guard-1161):
# an id this rejects falls through to evaluate()'s no-op ALLOW, unchecked.
_GOAL_ID_RE = goal_id_patterns.GOAL_ID_PLAIN  # seq is open-ended: guard-1161 — the literal lives in goal_id_patterns.py (). Deliberately NARROWER than the canonical validators on purpose, not a copy: this gate must skip the letter-suffix (g-NNN-NN-a) and cross-world (g-xw-...) shapes (see  / the 2026-10-06 note on ).
_CC_TYPES = r"(?:feat|fix|chore|docs|refactor|test|tests|perf|build|ci|revert|style)"
# A PR ref: "PR #528", "PR 528", "pull request #528", ".../pull/528", or a bare
# "#528" (two digits minimum, so list ranks like "#1" never count).
_PR_RE = re.compile(
    r"(?:\bPR\s*#?|\bpull request\s*#?|/pull/|(?<![\w&#])#)(\d{2,6})\b", re.I)
# A commit sha: 7-40 hex with at least one letter AND one digit, so neither a
# plain number nor an all-letter word ("deadbeef", "facade") can pass as one.
_SHA_RE = re.compile(
    r"(?<![0-9A-Za-z])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z])")
# A clause ends at a lone terminator + whitespace or at a blank line. Periods
# inside an ellipsis are not terminators: quoted defers elide with "...".
_CLAUSE_BREAK_RE = re.compile(r"\n\s*\n|(?<!\.)[.;!?](?!\.)(?=\s|$)")
_ID_LIST_PREFIX_RE = re.compile(r"(?:(?:g|asp)-\d{3}(?:-\d+)?[/,_-])+")
# The artifact noun must directly govern a hyphen-suffixed token; markers and
# predicate ids share the "<id>-<slug>" shape and are never named this way.
_ARTIFACT_NOUN_RE = re.compile(
    r"\b(?:branch(?:es)?|head|worktree|checkout|refs/heads)[\s:`'\"(]*$", re.I)
_UNLANDED_RE = re.compile(
    r"\b(?:is|are|still|remains?)\s+open\b|\bopen and\b|\bunmerged\b|\bunlanded\b"
    r"|\bundeployed\b|\bunpushed\b|\bdraft\b|\bnot an ancestor\b"
    r"|\bnot\s+(?:yet\s+)?(?:merged|landed|deployed|released|pushed"
    r"|on\s+(?:main|master|dev))\b"
    r"|\bto\s+be\s+(?:merged|landed|deployed|released|pushed)\b"
    r"|\b(?:awaiting|pending)\s+(?:the\s+)?(?:merge|review|approval|deploy\w*"
    r"|release|push)\b"
    r"|\buntil\b[^.;\n]{0,80}\b(?:merges|lands|is merged|deploys)\b", re.I)
_GRANT_VERB_RE = re.compile(
    r"\b(merge|merges|merging|push|pushes|pushing|deploy|deploys|deploying|"
    r"release|releases|releasing|roll ?back|rolls back|rolling back)\b", re.I)
# A stored-wait defer names its unmet gate first: "precondition_unmet:pr1014-merged"
# or "precondition_unmet: PR 945 (...) goes in only at its TURN". The leading id
# list is comma-joined ids before any free text; a PR-merge predicate id in it is a
# PR the defer says has not merged (, 2026-11-28).
_PRECOND_PREFIX_RE = re.compile(r"\s*precondition_unmet:\s*", re.I)
_PRECOND_ID_LIST_RE = re.compile(r"[A-Za-z0-9][\w.-]*(?:\s*,\s*[A-Za-z0-9][\w.-]*)*")
_PR_WAIT_ID_RE = re.compile(r"(?:^|[-_])pr[-_]?(\d{2,6})[-_](?:merged|landed)(?=$|[-_])", re.I)
_LANDED_RE = re.compile(r"\b(?:merged|landed|deployed|released)\b", re.I)
# A `precondition_unmet:` defer states its gate first, so its first clause names what is
# still AWAITED. There a copular landing state on the goal's own artifact ("the PR for branch
# X exists and is merged to origin/dev") is the awaited state, the sense the `until` arm of
# _UNLANDED_RE already gives "until X is merged" (). History carries its evidence
# AFTER the landing word (a sha, a date or time, a run result), and a bare past tense
# ("PR #523 merged 4bf785a4") has no copula: only the copular state without that evidence
# counts. Date and time carry no word boundary on purpose: "2026-12-20T10:00Z" has none.
_AWAITED_LANDING_RE = re.compile(
    r"\b(?:is|are|be|gets?)\s+(?:merged|landed|deployed|released|pushed)\b", re.I)
_LANDING_EVIDENCE_RE = re.compile(
    r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)|(?<!\d)\d{1,2}:\d{2}(?!\d)"
    r"|\bsuccess(?:ful(?:ly)?)?\b|\bsucceeded\b", re.I)
_AWAITED_NOTE = (" (a precondition_unmet defer states what is still awaited, so \"merged\" "
                 "there means not yet merged)")
# A decomposition successor's origin_signal names the goal it decomposed from
# ("decomposition:"). A PR opened by that origin carries the ORIGIN's id,
# so neither ownership lane (which bind a goal's OWN id) sees it — the successor then
# defers on an artifact nobody is left to land (,  waited 39 h
# on a merge that was its own step 2). The origin id counts as the goal's own here.
_ORIGIN_SIGNAL_RE = re.compile(r"\s*decomposition:\s*(g-\d{3}-\d+)\b")


def _own_ids(goal_id: str, goal_record: Any) -> List[str]:
    """The ids whose artifacts are the goal's own: its own id, plus the id it
    decomposed from when its origin_signal says so (g-115-16230). Deduplicated,
    own id first; a malformed origin_signal contributes nothing."""
    ids = [goal_id]
    if isinstance(goal_record, dict):
        m = _ORIGIN_SIGNAL_RE.search(str(goal_record.get("origin_signal") or ""))
        if m and m.group(1) != goal_id:
            ids.append(m.group(1))
    return ids


def _empty(skip_reason: Optional[str] = None) -> Dict[str, Any]:
    return {
        "refuse": False,
        "reason": None,
        "artifacts": [],
        "bindings": [],
        "advisories": [],
        "checked": skip_reason is None,
        "skip_reason": skip_reason,
    }


def _record_text(goal_record: Any) -> List[tuple]:
    """(field, text) for each narrative field present, lists and dicts flattened."""
    out = []
    if not isinstance(goal_record, dict):
        return out
    for field in NARRATIVE_FIELDS:
        v = goal_record.get(field)
        if isinstance(v, (list, tuple)):
            v = "\n\n".join(str(x) for x in v)
        elif isinstance(v, dict):
            v = "\n\n".join(str(x) for x in v.values())
        if isinstance(v, str) and v.strip():
            out.append((field, v))
    return out


def _clause(text: str, start: int, end: int) -> str:
    """The clause of `text` containing [start, end)."""
    left = 0
    for m in _CLAUSE_BREAK_RE.finditer(text, 0, start):
        left = m.end()
    m = _CLAUSE_BREAK_RE.search(text, end)
    return text[left:(m.start() if m else len(text))]


def _token_matches(goal_id: str, text: str) -> List[tuple]:
    """(start, end, token) for every ARTIFACT-shaped token in `text` carrying
    goal_id: a conventional-commit scope, a path-shaped branch, or a
    hyphen-suffixed token that an artifact noun directly governs."""
    gid = re.escape(goal_id)
    found = []
    branch_re = re.compile(
        r"(?<![A-Za-z0-9._/-])"
        r"(?P<pre>[A-Za-z][A-Za-z0-9._-]*[/_-])?"
        + gid +
        r"(?![0-9])"
        r"(?P<suf>[-_.][A-Za-z][A-Za-z0-9._/-]*|/[A-Za-z](?!-\d)[A-Za-z0-9._/-]*)?")
    # An audit-reports/<own-goal-id>/... path is an EVIDENCE folder — a record of
    # work already done (the same reading as _target_state.py's documentation-only
    # exclusion, ) — never an artifact waiting to land. Counting it as
    # a path-shaped own-token let lane 2 bind another goal's PR whenever a clause
    # cited the evidence path beside that PR (, spark sq-013 of
    # : a defer naming PR 1105 — another goal's — was refused because
    # the progress_note held the PR number beside
    # audit-reports//unit-restack-measure-20261119).
    evidence_re = re.compile(r"(?:^|/)audit-reports/" + gid + r"(?:/|$)")
    for m in branch_re.finditer(text):
        pre, suf = m.group("pre"), m.group("suf")
        if pre and _ID_LIST_PREFIX_RE.fullmatch(pre):
            pre = None  # "/" is an id list, not a branch
        if not pre and not suf:
            continue  # a bare id is prose
        token = ((pre or "") + goal_id + (suf or "")).rstrip("._/-")
        if evidence_re.search(token):
            continue  # an evidence folder, not an unlanded artifact ()
        start = m.start() + (0 if pre else len(m.group("pre") or ""))
        path_shaped = bool(pre and pre.endswith("/"))
        if not path_shaped and not _ARTIFACT_NOUN_RE.search(text[max(0, start - 48):start]):
            continue  # a marker or predicate id, not an artifact
        found.append((start, m.end(), token))
    cc_re = re.compile(
        r"\b" + _CC_TYPES + r"\((?:[^()\n]*?[,\s/])?" + gid + r"(?![0-9])[^()\n]*\)!?:")
    for m in cc_re.finditer(text):
        found.append((m.start(), m.end(), m.group(0)))
    return sorted(found)


def own_artifact_tokens(goal_id: str, text: Any) -> List[str]:
    """Artifact tokens in `text` that carry `goal_id` (deduplicated)."""
    seen: List[str] = []
    for _s, _e, tok in _token_matches(goal_id, str(text or "")):
        if tok not in seen:
            seen.append(tok)
    return seen


def external_refs(text: Any) -> Dict[str, List[str]]:
    """PR numbers and commit shas a defer names."""
    body = str(text or "")
    prs = sorted({m.group(1) for m in _PR_RE.finditer(body)}, key=int)
    shas = sorted({m.group(0).lower() for m in _SHA_RE.finditer(body)})
    return {"prs": prs, "shas": shas}


def _gap_is_one_clause(text: str, a_end: int, b_start: int) -> bool:
    gap = text[a_end:b_start]
    return len(gap) <= BIND_WINDOW and not _CLAUSE_BREAK_RE.search(gap)


def _span_gap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    """Characters between two spans; 0 when they touch or overlap."""
    return max(b_start - a_end, a_start - b_end, 0)


def _rival_tokens(text: str, own: List[str]) -> List[tuple]:
    """(start, end, token) for every artifact token in `text` that carries ANOTHER goal's id."""
    found: List[tuple] = []
    seen = set(own)
    for m in goal_id_patterns.GOAL_ID_IN_TEXT.finditer(text):
        if m.group(0) not in seen:
            seen.add(m.group(0))
            found.extend(_token_matches(m.group(0), text))
    return found


def record_bindings(goal_id: str, refs: Dict[str, List[str]],
                    goal_record: Any, *, exclusive: bool = False) -> List[Dict[str, str]]:
    """Refs the goal's own record binds, inside one clause, to one of its own
    artifact tokens: the goal saying "that PR / commit is mine".

    `exclusive` (the stored-wait twin, g-370-12187): a ref whose NEAREST artifact token in
    the clause carries another goal's id is that goal's. A stacked goal's note reads "branch
    alpha/<own>, base alpha/<foundation> (PR 56)": PR 56 is the foundation's, and waiting
    for it is what pr_merged is for."""
    prs = set(refs.get("prs") or [])
    shas = [s.lower() for s in (refs.get("shas") or [])]
    if not prs and not shas:
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    own = _own_ids(goal_id, goal_record)
    for field, text in _record_text(goal_record):
        rivals = _rival_tokens(text, own) if exclusive else []
        for oid in own:
            tokens = _token_matches(oid, text)
            if not tokens:
                continue
            hits = []
            for m in _PR_RE.finditer(text):
                if m.group(1) in prs:
                    hits.append((m.start(), m.end(), "PR #" + m.group(1), m.group(1)))
            for m in _SHA_RE.finditer(text):
                val = m.group(0).lower()
                for s in shas:
                    if val.startswith(s) or s.startswith(val):
                        hits.append((m.start(), m.end(), "commit " + val, s))
            for hs, he, label, key in hits:
                for ts, te, tok in tokens:
                    if ts < he and hs < te:
                        continue  # overlapping spans are one token, not a binding
                    ok = (_gap_is_one_clause(text, te, hs) if te <= hs
                          else _gap_is_one_clause(text, he, ts))
                    if not ok or (key, tok) in seen:
                        continue
                    if any(_span_gap(hs, he, rs, re_) < _span_gap(hs, he, ts, te)
                           and not (rs < he and hs < re_)
                           and (_gap_is_one_clause(text, re_, hs) if re_ <= hs
                                else _gap_is_one_clause(text, he, rs))
                           for rs, re_, _t in rivals):
                        continue  # a nearer artifact of ANOTHER goal owns this ref
                    seen.add((key, tok))
                    lo, hi = min(hs, ts), max(he, te)
                    out.append({"ref": label, "key": key, "token": tok, "field": field,
                                "clause": " ".join(text[lo:hi].split())[:240],
                                "owner": oid})
        if not exclusive:
            out.extend(_paragraph_bindings(
                own, prs, text, field, {o["key"] for o in out}))
    return out


_PARAGRAPH_RE = re.compile(r"\S[\s\S]*?(?=\n\s*\n|\Z)")


def _paragraph_bindings(own: List[str], prs: set, text: str, field: str,
                        seen_keys: set) -> List[Dict[str, str]]:
    """Lane 2b (): a PR the goal's record ties to its own artifact in DIFFERENT
    sentences of ONE paragraph ("PR 1409 is open. Its head branch is fix/<own-id>-x."), which the
    one-clause window of record_bindings cannot see. Offline and narrow on purpose (g-374-2978
    is the opposite error): the paragraph must name exactly ONE PR, that PR must be one the
    defer names, and no artifact token of another goal may appear in the paragraph."""
    out: List[Dict[str, str]] = []
    for pm in _PARAGRAPH_RE.finditer(text):
        para = pm.group(0)
        nums = {m.group(1) for m in _PR_RE.finditer(para)}
        if len(nums) != 1:
            continue
        key = next(iter(nums))
        if key not in prs or key in seen_keys or _rival_tokens(para, own):
            continue
        for oid in own:
            tokens = _token_matches(oid, para)
            if tokens:
                seen_keys.add(key)
                out.append({"ref": "PR #" + key, "key": key, "token": tokens[0][2],
                            "field": field, "clause": " ".join(para.split())[:240],
                            "owner": oid})
                break
    return out


def _wait_id_prs(body: str) -> Dict[str, str]:
    """PR number -> id, for each PR-merge predicate id in the leading id list of a
    precondition_unmet: defer. Ids later in the text are history, not the gate."""
    m = _PRECOND_PREFIX_RE.match(body)
    ids = _PRECOND_ID_LIST_RE.match(body, m.end()) if m else None
    out: Dict[str, str] = {}
    for tok in re.split(r"\s*,\s*", ids.group(0)) if ids else []:
        w = _PR_WAIT_ID_RE.search(tok)
        if w:
            out.setdefault(w.group(1), tok)
    return out


def _stored_pr_waits(goal_record: Any) -> Dict[str, str]:
    """PR number -> id of each pr_merged entry in the record's verification.preconditions."""
    v = goal_record.get("verification") if isinstance(goal_record, dict) else None
    pcs = v.get("preconditions") if isinstance(v, dict) else None
    out: Dict[str, str] = {}
    for p in pcs if isinstance(pcs, list) else []:
        if not isinstance(p, dict) or p.get("type") != "pr_merged":
            continue
        pr = str(p.get("pr", "")).strip()
        if pr.isdigit():
            out.setdefault(pr, str(p.get("id") or "pr_merged"))
    return out


def _probe_citation_re():
    try:
        from .defer_routing_target import _PROBE_CITATION_RE
        return _PROBE_CITATION_RE
    except Exception:
        return None


def _awaits_landing(clause: str) -> bool:
    """True when `clause` says its artifact IS (or must be) merged, landed, deployed, released
    or pushed with no evidence after that word: the awaited state of a gate clause, not a
    recounted landing."""
    m = _AWAITED_LANDING_RE.search(clause)
    if m is None:
        return False
    rest = clause[m.end():]
    return not (_SHA_RE.search(rest) or _LANDING_EVIDENCE_RE.search(rest))


def _unlanded_kind(clause: str, gate: bool) -> Optional[str]:
    """How `clause` says its artifact has not landed: "unlanded" when it says so outright,
    "awaited" when `gate` (the first clause of a precondition_unmet defer) states the landing
    as the condition, else None."""
    if _UNLANDED_RE.search(clause):
        return "unlanded"
    return "awaited" if gate and _awaits_landing(clause) else None


def evaluate(goal_id: str, text: Any, *, goal_record: Any = None) -> Dict[str, Any]:
    """Refuse a defer whose clearing event is the goal's OWN unlanded artifact.

    ALWAYS returns the same shape; every failure path is a no-op ALLOW.

        {"refuse": bool, "reason": str|None,
         "artifacts": [{token, clause[, awaited]}], "bindings": [{ref, token, field,
         clause, defer_clause[, awaited]}], "advisories": [str],
         "checked": bool, "skip_reason": str|None}

    `goal_record` is the goal's stored record (lane 2 reads only
    NARRATIVE_FIELDS). Without it lane 2 is skipped, never guessed.
    """
    try:
        body = str(text or "")
        if not body.strip():
            return _empty("empty defer_reason")
        if not isinstance(goal_id, str) or not _GOAL_ID_RE.match(goal_id):
            return _empty("goal id is not g-NNN-NN shaped")
        result = _empty()
        own = _own_ids(goal_id, goal_record)
        # The first clause of a precondition_unmet defer is its gate (_awaits_landing).
        gated = bool(_PRECOND_PREFIX_RE.match(body))
        brk = _CLAUSE_BREAK_RE.search(body)
        first_end = brk.start() if brk else len(body)
        for oid in own:
            for s, e, tok in _token_matches(oid, body):
                clause = _clause(body, s, e)
                kind = _unlanded_kind(clause, gated and s < first_end)
                if kind:
                    art = {"token": tok, "clause": " ".join(clause.split())[:240],
                           "owner": oid}
                    if kind == "awaited":
                        art["awaited"] = True
                    result["artifacts"].append(art)
        if goal_record is None:
            result["skip_reason"] = "no goal record supplied; lane 2 skipped"
        else:
            refs = external_refs(body)
            wait_ids = _wait_id_prs(body)
            stored = _stored_pr_waits(goal_record) if gated else {}
            refs["prs"] = sorted(set(refs["prs"]) | set(wait_ids), key=int)
            bound = {b["key"]: b for b in record_bindings(goal_id, refs, goal_record)}
            for m in list(_PR_RE.finditer(body)) + list(_SHA_RE.finditer(body)):
                key = m.group(1) if m.re is _PR_RE else m.group(0).lower()
                b = bound.get(key)
                if b is None or any(x["key"] == key for x in result["bindings"]):
                    continue
                clause = _clause(body, m.start(), m.end())
                kind = _unlanded_kind(clause, gated and m.start() < first_end)
                extra = {"awaited": True} if kind == "awaited" else {}
                if kind is None:
                    # The first clause of a stored-wait defer states its gate; when
                    # the record stores this PR's merge as the wait and the clause
                    # does not say it merged, the PR is the unlanded gate.
                    if not (m.re is _PR_RE and key in stored and m.start() < first_end
                            and not _LANDED_RE.search(clause)):
                        continue
                    extra = {"wait": stored[key]}
                result["bindings"].append(
                    dict(b, defer_clause=" ".join(clause.split())[:240], **extra))
            for key, tok in wait_ids.items():
                b = bound.get(key)
                if b is None or any(x["key"] == key for x in result["bindings"]):
                    continue
                result["bindings"].append(dict(
                    b, defer_clause=" ".join(_clause(body, 0, 0).split())[:240], wait=tok))
        # Decision first, prose second (guard-3803).
        result["refuse"] = bool(result["artifacts"] or result["bindings"])
    except Exception:
        return _empty("self-artifact check failed internally; allowed")

    if result["refuse"]:
        try:
            lines = [REFUSAL_PREFIX + " " + goal_id + ": this defer waits on the "
                     "goal's OWN unlanded artifact, and the goal's own execution "
                     "is the only actor that lands it. The defer suspends that "
                     "execution, so every re-probe will answer 'not yet' forever "
                     "— a deadlock by construction (g-373-12, 2026-09-15)."]
            for a in result["artifacts"]:
                lines.append("  - the defer names " + a["token"] + ", which "
                             "carries " + goal_id + ", as unlanded: \""
                             + a["clause"] + "\""
                             + (_AWAITED_NOTE if a.get("awaited") else ""))
            for b in result["bindings"]:
                lines.append("  - the defer names " + b["ref"] + " as unlanded (\""
                             + b["defer_clause"] + "\""
                             + (", stored wait " + b["wait"] if b.get("wait") else "")
                             + "), and this goal's own "
                             + b["field"] + " ties it to " + b["token"] + ": \""
                             + b["clause"] + "\""
                             + (_AWAITED_NOTE if b.get("awaited") else ""))
            lines.append("Two legal responses: (1) LAND IT — merge, push or "
                         "deploy your own artifact now (standing grants cover a "
                         "clean non-draft PR; see capability-routing.md), then "
                         "write no defer; or (2) STATE WHY YOU CANNOT — re-send "
                         "with --force-defer \"<why this artifact cannot land "
                         "now>\", the same override the capability gate uses.")
            result["reason"] = "\n".join(lines)
        except Exception:
            result["reason"] = (REFUSAL_PREFIX + " " + goal_id
                                + ": the defer waits on the goal's own artifact.")
        return result

    try:
        probe_re = _probe_citation_re()
        verb = _GRANT_VERB_RE.search(body)
        if verb and probe_re is not None and not probe_re.search(body):
            result["advisories"].append(
                ADVISORY_PREFIX + " " + goal_id + ": this defer's clearing event "
                "names a standing-grant action ('" + verb.group(0) + "') and "
                "cites no probe. probe-before-defer rule 1 asks for the probe "
                "before the defer: cite its output, or say WHY NOT NOW. NOT "
                "refused — the defer still applies.")
    except Exception:
        pass
    return result


# --- The stored-wait twin () ---------------------------------------------
# What a stored wait can be waiting on: a PR's merge or ready flip by its structured type,
# or a command that names a PR and says merge or landed in its own text.
_PR_WAIT_TYPES = ("pr_merged", "pr_ready")
# A command wait counts only when the WHOLE command is one merge probe:
#   [source core/scripts/_paths.sh &&] bash <dir>/pr-merged-probe.sh --repo R --pr 420 [--safety-after T]
# ("-or-safety" ends at a net time as well). Anything longer is an alternation of signals, the
# fleet's own idiom (a seat's TURN post, a head move, a net time) and it clears another way;
# refusing it would refuse the very seat-turn wait this gate points the writer to.
_CMD_MERGE_PROBE_RE = re.compile(
    r'^\s*(?:source\s+\S+_paths\.sh\s*&&\s*)?bash\s+"?[^\s"]*?'
    r'(?:pr[-_]merged|merged[-_]pr|pr[-_]landed)[-\w]*\.sh"?(?P<args>[^|;&<>\n]*)$', re.I)
_CMD_PR_FLAG_RE = re.compile(r"--pr\b[\s=]+(?:[\w.-]+/[\w.-]+:)?#?(\d{2,6})\b", re.I)
_PR_NUMBER_RE = re.compile(r"\d{2,6}")


def _normalized(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The entry in predicate.py's vocabulary (a type alias resolved), or as given."""
    try:
        from predicate import normalize_check
        out = normalize_check(entry)
        return out if isinstance(out, dict) else entry
    except Exception:
        return entry


def landing_prs(entry: Any) -> List[str]:
    """The PR numbers a stored wait ends on, or [] when it is not a wait on a landing.

    pr_merged and pr_ready name the PR in their `pr` field. A command_succeeds wait counts
    only when the whole command is one merge probe with a --pr flag (see _CMD_MERGE_PROBE_RE).
    A one-digit number is not counted, as in external_refs (a list rank is not a PR)."""
    if not isinstance(entry, dict):
        return []
    entry = _normalized(entry)
    kind = str(entry.get("type") or "")
    found: List[str] = []
    if kind in _PR_WAIT_TYPES:
        pr = entry.get("pr")
        if isinstance(pr, int) and not isinstance(pr, bool):
            found = [str(pr)]
        elif isinstance(pr, str):
            found = [pr.strip()]
    elif kind == "command_succeeds":
        probe = _CMD_MERGE_PROBE_RE.match(str(entry.get("command") or ""))
        if probe:
            found = [m.group(1) for m in _CMD_PR_FLAG_RE.finditer(probe.group("args"))]
    return sorted({n for n in found if _PR_NUMBER_RE.fullmatch(n)}, key=int)


_HOST_FIELDS = ("PR head branch", "PR title")


def _fact_bindings(goal_id: str, prs: List[str], pr_facts: Any, goal_record: Any) -> List[Dict[str, str]]:
    """Refs the CODE HOST ties to the goal (lane 3): the PR's own head branch, or failing that
    its title, carries one of the goal's ids. `pr_facts` is {pr number: {"headRefName",
    "title"}}, as `gh pr view --json headRefName,title` answers it. The CLI reads it; the
    daemon never does (no network in a write path), and a ref with no facts binds nothing.

    The first field that names ANY goal decides: a head branch carrying another goal's id is
    that goal's PR whatever the title says, so a stacked goal's wait on its foundation PR
    stands. Lane 2 reads the goal's own words, and a Body records a PR against its head
    commit as often as against its branch (measured 2026-12-08, g-370-12187: 2 of the 11 own-PR
    waits in the live store were found from the record alone, all 11 from the code host)."""
    out: List[Dict[str, str]] = []
    if not isinstance(pr_facts, dict):
        return out
    own = _own_ids(goal_id, goal_record)
    for n in prs:
        facts = pr_facts.get(n)
        if not isinstance(facts, dict):
            continue
        title = str(facts.get("title") or "")
        for field, text in (("PR head branch", str(facts.get("headRefName") or "")), ("PR title", title)):
            named = {m.group(0) for m in goal_id_patterns.GOAL_ID_IN_TEXT.finditer(text)}
            if not named:
                continue
            mine = [i for i in own if i in named]
            if mine:
                out.append({"ref": "PR #" + n, "key": n, "token": text.strip()[:120], "field": field,
                            "clause": " ".join(title.split())[:240], "owner": mine[0]})
            break
    return out


def evaluate_precondition(goal_id: str, entry: Any, *, goal_record: Any = None,
                         pr_facts: Any = None) -> Dict[str, Any]:
    """Refuse a stored wait whose clearing event is the goal's OWN pull request landing.

    The twin of evaluate() for one verification.preconditions entry, with the same return
    shape and the same ownership test: a PR the wait names is the goal's own when the goal's
    record (lane 2), or the wait's own words (lane 1), bind that PR number within one clause
    to an artifact token carrying the goal's id, or its decomposition origin's. Lane 3, when
    the caller supplies `pr_facts`: the code host says the PR's head branch (or title) carries it.

    ALWAYS returns the same shape; every failure path is a no-op ALLOW. `goal_record` is the
    goal's stored record; without it only the wait's own words can bind.
    """
    try:
        if not isinstance(entry, dict):
            return _empty("the wait is not an object")
        if not isinstance(goal_id, str) or not _GOAL_ID_RE.match(goal_id):
            return _empty("goal id is not g-NNN-NN shaped")
        prs = landing_prs(entry)
        if not prs:
            return _empty()
        result = _empty()
        refs = {"prs": prs, "shas": []}
        wait_id = str(entry.get("id") or entry.get("type") or "wait")
        own_words = {
            "description": "\n\n".join(v for v in entry.values() if isinstance(v, str) and v.strip()),
            "origin_signal": goal_record.get("origin_signal") if isinstance(goal_record, dict) else None,
        }
        found = [dict(b, field="wait text")
                 for b in record_bindings(goal_id, refs, own_words, exclusive=True)]
        if isinstance(goal_record, dict):
            found += record_bindings(goal_id, refs, goal_record, exclusive=True)
        else:
            result["skip_reason"] = "no goal record supplied; lane 2 skipped"
        found += _fact_bindings(goal_id, prs, pr_facts, goal_record)
        seen = set()
        for b in found:
            if b["key"] not in seen:
                seen.add(b["key"])
                result["bindings"].append(dict(b, wait=wait_id))
        # Decision first, prose second (guard-3803).
        result["refuse"] = bool(result["bindings"])
    except Exception:
        return _empty("self-artifact wait check failed internally; allowed")

    if result["refuse"]:
        try:
            lines = [PRECONDITION_REFUSAL_PREFIX + " " + goal_id + ": the stored wait "
                     + str(result["bindings"][0]["wait"]) + " ends only when the goal's OWN "
                     "pull request lands, and landing it is this goal's own work. The selector "
                     "withholds a goal whose stored wait is unmet, so no Body can claim the "
                     "goal when its merge turn opens, and the turn passes unstarted "
                     "(g-374-2064 and PR 1222, 2026-12-08T08:27Z, g-370-12187)."]
            for b in result["bindings"]:
                if b["field"] == "wait text":
                    who = "the wait's own text"
                elif b["field"] in _HOST_FIELDS:
                    who = "the code host's record of that PR (its " + b["field"][3:] + ")"
                else:
                    who = "this goal's own " + b["field"]
                lines.append("  - the wait names " + b["ref"] + ", and " + who + " ties it to "
                             + b["token"] + ": \"" + b["clause"] + "\"")
            lines.append(
                "Store the wait the goal really has instead: a seat-turn wait, which ends when "
                "the DEV sequencer seat posts the TURN naming this goal, so the goal is "
                "claimable the moment its turn opens. From a seat WAITS line: "
                "dev-sequencer-waits-gate.sh write --draft-text FILE --post-id ID --posted-at TS. "
                "For one goal: a command_succeeds entry whose command is 'source "
                "core/scripts/_paths.sh && bash \"$WORLD_PATH/scripts/dev-sequencer-waits-gate.sh\" "
                "check --goal " + goal_id + " --after <time of your READY post> "
                "--safety-after <net> || gh pr view <n> --repo <owner>/<name> --json state -q .state "
                "| grep -qxE \"MERGED|CLOSED\"'. Keep the second half: a batch merge posts no TURN "
                "for its members, so the turn alone would hold the goal until the net (g-353-13728). "
                "If the PR can land now, land it. If no Body of this goal has to run the merge (the "
                "seat's batch or the owner lands it), keep the wait as type pr_merged (repo, pr) and "
                "say who lands it: send the same entry again with --force-defer \"<who lands it and "
                "why>\", the one override the defer gates use. Never store that wait as "
                "not_machine_checkable, which nothing re-reads, or as a command that reads a window "
                "of the board, which ends without the merge.")
            result["reason"] = "\n".join(lines)
        except Exception:
            result["reason"] = (PRECONDITION_REFUSAL_PREFIX + " " + goal_id
                                + ": the stored wait ends on the goal's own pull request landing.")
    return result
