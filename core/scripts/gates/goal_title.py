"""Goal-title standard check — warn-first gate (owner directive 2026-12-10).

The standard is `core/config/conventions/goal-titles.md`; this module is its
mechanical half. Measured before it shipped: the median goal title grew from 61
characters (April 2026) to about 160 (December), while the backlog views still
show 37-60 characters, so the part a reader sees had become a label and a goal
id. Nothing checked a title when it was written. Every place a title is written
now runs `evaluate()`: add-goal, update-goal with field=title, and the seed goals
of a new aspiration (mind_api/src/endpoints/aspirations_write.py).

WARN-FIRST (the description_length.py precedent): every rule warns. A rule
refuses only once it is listed in `refuse_rules` of core/config/goal-titles.yaml,
which is meant to happen after its false alarms have been counted
(`bash core/scripts/goal-title-check.sh report`). Every call logs one firing to
the shared gate-firings store under GATE_ID, including the clean (noop) ones, so
fired/invoked is a rate.

Rules (ids are stable; the report and refuse_rules key on them). The number is
the rule of the standard each one checks:

    too-long     1  longer than max_chars, or more than one line
    cut-off      1  ends in "..." or a single-character ellipsis
    verb-first   2  does not start with a verb or an allowed label
    goal-id      3  names another goal, aspiration or store record id
    pr-number    3  names a pull-request or issue number
    hex-id       3  carries a commit hash or another hex id
    date-time    3  carries a date or a clock time
    file-path    3  carries a file name or a path
    code-name    4  carries a function, variable or command-line flag name
    pasted-text  5  carries pasted machine text: an email reply prefix, a
                    status emoji, a verdict or alarm line
    look-alike   6  its first lookalike_chars characters match an open goal

Allowed labels: a leading "Label:" passes when its first word is a verb
("Fix:", "Investigate:", "Forge skill:") or one of the few non-verb labels the
framework reads (Idea, Recurring, Residual, Question, Blocker, USER DIRECTIVE,
PARKED tracker), or a title prefix the deployment routes on
(world/config/capability-routing.yaml title_prefix_routes). Removing a label the
code reads would misroute the goal, so the check never asks for that.

Public API:
    RULE_IDS, GATE_ID, DEFAULTS
    check(title, *, sibling_titles=(), config=None) -> list[dict]
    suggest(title) -> str | None
    fix(rule, config=None) -> str
    evaluate(title, *, sibling_titles=(), config=None, override=None,
             site="add-goal", source=None, origin_signal=None, goal_id=None,
             meta_dir=None) -> dict
    load_config(project_root) -> dict
    open_sibling_titles(items, *, exclude_id=None) -> list[str]
    compose_title(head, subject="", *, sep=" — ", tail="", fallback=None,
                  config=None) -> str
    reference_spans(text) -> list[tuple]

Contract: evaluate(), load_config() and compose_title() never raise. A broken
check must not block a goal write (fail open, and say so on stderr and in the
firing log); a title a script cannot compose falls back to its fixed head.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

GATE_ID = "goal-title"

DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "max_chars": 80,
    "lookalike_chars": 40,
    "refuse_rules": (),
}

# (rule id, rule of the standard, the fix the warning offers)
_RULES = (
    ("too-long", 1, "one line, at most {max_chars} characters"),
    ("cut-off", 1, "write the whole title; a cut-off paste hides what the goal does"),
    ("verb-first", 2, "start with the action (a verb), or with an allowed label"),
    ("goal-id", 3, "say what to do; put the other record's id in the description "
                   "or a field (depends_on or blocked_by when this goal waits on "
                   "it; origin_signal unblock:<goal-id> when this goal unblocks "
                   "it), not the title"),
    ("pr-number", 3, "name the change in words; put the PR number in the description"),
    ("hex-id", 3, "put commit hashes and other hex ids in the description"),
    ("date-time", 3, "put dates and times in a field (deadline, deferred_until) "
                     "or the description"),
    ("file-path", 3, "name the thing in plain words, not its file"),
    ("code-name", 4, "use plain words, not function, variable or flag names"),
    ("pasted-text", 5, "do not paste an email subject, alarm name or verdict "
                       "line; say what to do and quote the text in the description"),
    ("look-alike", 6, "its first {lookalike_chars} characters match another open "
                      "goal; put what differs first, or file one goal for the batch"),
)
RULE_IDS = tuple(r[0] for r in _RULES)
_RULE_NUMBER = {r[0]: r[1] for r in _RULES}
_RULE_FIX = {r[0]: r[2] for r in _RULES}

# Goal statuses that leave the open list (a closed goal cannot be confused with
# a new one in any view that matters).
_TERMINAL = frozenset({"completed", "skipped", "expired", "decomposed",
                       "superseded", "cancelled"})

# Imperative verbs that open titles. Built from the first words of 7,371 real
# titles (2026-12-10) plus common imperatives; a word may also be a noun
# ("Plan", "Test") — a false pass is cheaper than a false alarm here. A missing
# verb shows up as a verb-first false alarm in the report: add it here.
_VERBS = frozenset("""
accept activate adapt add adjudicate adjust adopt aggregate align allow amend
analyse analyze annotate answer apply approve archive arm ask assert assess
assign attach attempt attribute audit author automate await
backfill backport baseline batch benchmark bind bisect block bootstrap bound
bridge bring broadcast build bump
cache calibrate call cancel cap capture carry catch census centralise centralize
change check choose cite clarify classify clean clear close codify collapse
collect combine comment commit compact compare compile complete compose compress
compute
configure confirm connect consolidate construct consume contain continue
convert coordinate copy correct count create credit cull cure cut
debug decide declare decline decompose dedupe deduplicate default define delete
deliver demo demote deploy deprecate derive describe design detach detect
determine develop diagnose diff disable discover discuss dismiss dispatch
disposition dispose distill do document downgrade draft drain drive drop dry-run
dump
edit elevate eliminate email embed emit enable encode encrypt end enforce
enrich ensure enumerate escalate establish estimate evaluate evict examine
exclude execute exercise expand expire explain export expose extend extract
fail fan fence fetch file fill filter finalize find finish fire fix flag flip
flush fold follow force forecast forge fork form format forward free freeze
gate gather generate get give go grade grant ground group groom guard
halt halve hand handle harden harvest heal help hide hoist hold honor honour
hook host
identify implement import improve include increase index ingest initialise
initialize inject insert inspect install instrument integrate interview
introduce invalidate invert investigate invite invoke isolate
join keep kick kill
label land launch learn leave let lift limit link lint list load localise
localize locate lock log look lower
maintain make map mark mask match measure mechanise mechanize memoize merge
migrate mine minimise
minimize mirror mitigate model modify monitor mount move
name narrow normalize note notify nudge
observe obtain offload omit onboard open optimise optimize order organise
organize outline overhaul override own
pace pack page pair parallelise parallelize parameterise parameterize park parse
partition pass patch pause pay
persist pick pilot pin pipe pivot plan play poll port post postpone predict
prepare present preserve prevent price print prioritise prioritize probe process
produce profile promote propagate propose protect prove provide provision prune
publish pull purge push put
qualify quantify quarantine query queue
raise rank rate ratify reach read realign reap rebalance rebase reboot rebuild
recalibrate recheck reclaim recompute reconcile record recover redeploy redesign
redact redirect reduce refactor refile refine reflect reframe refresh refund
refuse
regenerate register reindex reinstate reject relabel relax relay release reload
remember
relocate remediate remove rename render renumber reopen reorder repair replace
replay reply repoint report reprioritise reprioritize reproduce request require
rerun reschedule rescope reseed reset reshape resize resolve respond restart
restate restore restrict restructure resume retarget retest rethink retire
retrain retrieve retry retune return reuse reveal revert review revise revisit
revoke rewire reword rework rephrase retitle rewrite roll rollback rotate route run
salvage sample sanitise sanitize save scaffold scale scan schedule scope score
screen script scrub seal search secure seed select send separate serialise
serialize serve set
settle share ship shorten show shrink shut sign silence simplify simulate size
sketch skip slice smoke snapshot solve sort spawn specify speed spike spin split
stabilise stabilize stage stamp standardise standardize start steer stop store
stream strip stub study submit subscribe summarise summarize supersede
support suppress surface survey suspend swap sweep switch sync
tackle tag take tally teach tear tell test throttle tidy tighten time toggle track
trace train transfer transition translate treat trial triage trigger trim trust
try tune turn
unarchive unblock unify uninstall unlock unpark unpin unstick untangle unwedge
unwire update upgrade upload use
validate verify version vet visit
wait wake walk warn watch weigh widen wind wire withdraw work wrap write
""".split())

# Non-verb labels the framework reads or requires (CLAUDE.md cognitive
# primitives; gates/user_leg_scope.py DECISION_TITLE_PREFIXES; residual and
# pending-question filing). Matched on the label's first word, case-insensitive.
_ALLOWED_LABEL_WORDS = frozenset({"idea", "recurring", "residual", "question",
                                  "blocker", "user", "parked"})

# A leading "Label: " — up to 40 characters before ": ". A colon with no space
# after it (a clock time, a URL scheme) is not a label.
_LABEL = re.compile(r"^(?P<label>[^:\n]{1,40}?):\s+")
_FIRST_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")

_GOAL_ID = re.compile(
    r"\b(?:g-\d{3,}-\d+(?:-[a-z0-9]+)?|asp-\d{3,}"
    r"|(?:rb|guard|bel|trans|sq|sig|sa|pt|gap)-\d+|pq-[a-z0-9][a-z0-9-]*"
    r"|msg-\d{8}-\d{6}(?:-[a-z]+-\d+)?)\b",
    re.IGNORECASE)
_PR_NUMBER = re.compile(r"\bPR\s?#?\d+\b|\bpull request\s#?\d+\b|(?<![\w&#])#\d{2,}\b",
                        re.IGNORECASE)
_HEX_ID = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")
# Digit lookarounds, not \b: "2026-12-10T15:00Z" has no word boundary at the T.
_DATE_TIME = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
                        r"|(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")
_CODE_EXT = (r"py|sh|bash|ps1|js|mjs|cjs|ts|tsx|jsx|java|kt|go|rs|rb|lua|luau|c|h|"
             r"cpp|cs|swift|md|json|jsonl|yaml|yml|toml|ini|cfg|conf|env|txt|csv|"
             r"sql|html|css|xml|lock|log")
_FILE_NAME = re.compile(r"(?<![\w@])[\w.-]*\w\.(?:" + _CODE_EXT + r")\b", re.IGNORECASE)
# A name like "next.js" is a product, not a file.
_NOT_A_FILE = re.compile(r"^(?:node|next|vue|nuxt|three|d3|chart|express|ember|"
                         r"socket\.io|alpine|backbone|react)\.js$", re.IGNORECASE)
# Slash-joined tokens. Only some are paths: see _path_hits().
_SLASHED = re.compile(r"(?<![\w:/.])[~.]{0,2}/?[\w.-]+(?:/[\w.-]+)+/?")
_FILE_LIKE_SEGMENT = re.compile(r"_|^[\w-]*\.[A-Za-z]\w{0,4}$")  # not "1.6", not "v1.2"
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]*[a-z0-9]\b")
_LOWER_CAMEL = re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b")
_NOT_CODE = frozenset({"iphone", "ipad", "ios", "macos", "ebay", "ipv4", "ipv6",
                       "iframe", "eslint", "pnpm", "kwh", "kb", "db", "vcpu"})
_CALL = re.compile(r"\b[A-Za-z_][\w.]*\(\)")
_FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]+")
# Pasted machine text. Case matters for the shouted markers: "VERDICT:" is a
# pasted verdict line, "the verdict" is prose.
_PASTED = re.compile(
    r"(?:^|[\s:])(?i:re|fwd?|fw)\s*:\s"          # email reply / forward prefix
    r"|[\u2705\u274c\u26a0\U0001F534\U0001F7E2\u2714\u2716]"  # status emoji
    r"|\bVERDICT\s*:|\bALARM\s*:|\[EXTERNAL\]|\bSubject:|\binsight_trigger\b")
_PAREN = re.compile(r"\s*\([^()]*\)")


def _is_verb(word: str) -> bool:
    w = word.lower().strip("'")
    if w.endswith("'s"):
        return False
    if w in _VERBS or w.replace("-", "") in _VERBS:  # back-port, re-state
        return True
    # re-gate, re-run, re-measure, un-park: a prefixed verb is a verb.
    for prefix in ("re-", "un-", "pre-", "co-", "auto-"):
        if w.startswith(prefix) and w[len(prefix):] in _VERBS:
            return True
    return False


_ROUTE_MODULE: List[Any] = []  # [module] once imported, [None] once it failed


def _routing_prefixes() -> List[str]:
    """Title prefixes the deployment routes work on (lowercased). Fail-open: a
    routing overlay that cannot be read allows nothing extra. The module is
    imported once; its table is read at each call (it can be reloaded)."""
    if not _ROUTE_MODULE:
        try:
            from gates import capability_route  # type: ignore
            _ROUTE_MODULE.append(capability_route)
        except Exception:  # noqa: BLE001 - optional overlay
            _ROUTE_MODULE.append(None)
    mod = _ROUTE_MODULE[0]
    try:
        return [str(p).lower() for p in (mod.TITLE_PREFIX_ROUTES if mod else ())]
    except Exception:  # noqa: BLE001
        return []


def _is_path(tok: str) -> bool:
    """A slash-joined token is a path when it is rooted (/x, ./x, ~/x), ends in a
    separator, or has a file-like segment (a "_" or an extension). Word lists
    ("read/write", "location/time/event") and rates ("1.6/min/unit") are not."""
    segs = [s for s in tok.strip("~./").split("/") if s]
    return (tok.startswith(("/", "./", "../", "~/")) or tok.endswith("/")
            or any(_FILE_LIKE_SEGMENT.search(s) for s in segs))


def _path_hits(text: str) -> List[str]:
    """Slash-joined tokens that are paths (_is_path)."""
    return [m.group(0) for m in _SLASHED.finditer(text) if _is_path(m.group(0))]


def _label_ok(label: str, title_lower: str) -> bool:
    first = _FIRST_WORD.match(label.strip())
    if first is None:
        return False
    word = first.group(0)
    if word.lower() in _ALLOWED_LABEL_WORDS or _is_verb(word):
        return True
    return any(title_lower.startswith(p) for p in _routing_prefixes())


def _starts_with_verb(text: str) -> bool:
    first = _FIRST_WORD.match(text.strip())
    return first is not None and _is_verb(first.group(0))


def _norm(text: str, n: int) -> str:
    return " ".join(text.lower().split())[:n]


def _cfg(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(DEFAULTS)
    merged.update(config or {})
    return merged


def _finding(rule: str, detail: str, match: Optional[str] = None) -> Dict[str, Any]:
    out = {"rule": rule, "standard_rule": _RULE_NUMBER[rule], "detail": detail}
    if match is not None:
        out["match"] = match
    return out


def _matches(rx: "re.Pattern[str]", text: str) -> List[str]:
    return [m.group(0).strip() for m in rx.finditer(text)]


def _outermost(tokens: List[str]) -> List[str]:
    """Distinct tokens, minus any contained in another ("x.py" inside "a/x.py",
    "load" inside "load()"), so a finding names each thing once."""
    uniq = list(dict.fromkeys(tokens))
    return [t for t in uniq if not any(t != o and t in o for o in uniq)]


def check(title: str, *, sibling_titles: Iterable[str] = (),
          config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Return one finding per broken rule (an empty list is a clean title).

    Pure: no I/O apart from the optional routing-prefix overlay. Each finding is
    {"rule", "standard_rule", "detail", "match"?}.
    """
    cfg = _cfg(config)
    title = title if isinstance(title, str) else ""
    text = title.strip()
    findings: List[Dict[str, Any]] = []
    if not text:
        return findings  # an empty title is refused by validation, not here

    max_chars = int(cfg["max_chars"])
    if "\n" in text or "\r" in text:
        findings.append(_finding("too-long", "more than one line"))
    elif len(text) > max_chars:
        findings.append(_finding("too-long", f"{len(text)} characters, max {max_chars}"))

    if text.endswith("...") or text.endswith("\u2026"):
        findings.append(_finding("cut-off", "ends in an ellipsis"))

    label = _LABEL.match(text)
    if label is not None:
        if not _label_ok(label.group("label"), text.lower()):
            findings.append(_finding(
                "verb-first", f"starts with the label {label.group('label')!r}",
                label.group("label")))
    elif not _starts_with_verb(text):
        first = _FIRST_WORD.match(text)
        word = first.group(0) if first and first.start() == 0 else text[:12]
        findings.append(_finding("verb-first", f"starts with {word!r}, not a verb", word))

    ids = _matches(_GOAL_ID, text)
    if ids:
        findings.append(_finding("goal-id", f"names {', '.join(ids[:3])}", ids[0]))
    prs = _matches(_PR_NUMBER, text)
    if prs:
        findings.append(_finding("pr-number", f"names {', '.join(prs[:3])}", prs[0]))
    hexes = _matches(_HEX_ID, text)
    if hexes:
        findings.append(_finding("hex-id", f"carries {', '.join(hexes[:3])}", hexes[0]))
    dates = _matches(_DATE_TIME, text)
    if dates:
        findings.append(_finding("date-time", f"carries {', '.join(dates[:3])}", dates[0]))

    files = _path_hits(text) + [f for f in _matches(_FILE_NAME, text)
                                if not _NOT_A_FILE.match(f)]
    file_hits = _outermost(files)
    if file_hits:
        findings.append(_finding("file-path", f"carries {', '.join(file_hits[:3])}",
                                 file_hits[0]))

    pasted = _matches(_PASTED, text)
    if pasted:
        findings.append(_finding("pasted-text", f"carries {pasted[0]!r}", pasted[0]))

    # Code names are looked for only in what the rules above did not already
    # report, so one token never counts under two rules. Every file token is
    # removed, not only the outermost: "b_c.py" can stand alone beside "a/b_c.py".
    residue = text
    for tok in sorted(set(ids + prs + hexes + dates + files + pasted), key=len,
                      reverse=True):
        residue = residue.replace(tok, " ")
    code = _outermost(
        _matches(_SNAKE, residue)
        + [c for c in _matches(_LOWER_CAMEL, residue) if c.lower() not in _NOT_CODE]
        + _matches(_CALL, residue) + _matches(_FLAG, residue))
    if code:
        findings.append(_finding("code-name", f"carries {', '.join(code[:3])}", code[0]))

    n = int(cfg["lookalike_chars"])
    mine = _norm(text, n)
    alike = [s for s in sibling_titles if isinstance(s, str) and s.strip()
             and _norm(s, n) == mine]
    if alike:
        findings.append(_finding(
            "look-alike", f"its first {n} characters match {len(alike)} open "
            f"goal(s), e.g. {alike[0][:n]!r}", alike[0][:n]))
    return findings


def _carries_reference(segment: str) -> bool:
    return bool(_GOAL_ID.search(segment) or _PR_NUMBER.search(segment)
                or _HEX_ID.search(segment) or _DATE_TIME.search(segment)
                or _FILE_NAME.search(segment) or _PASTED.search(segment)
                or segment.strip().lower().startswith("(from "))


def _tidy(text: str) -> str:
    """The two edits that never change what a title says: drop a trailing
    ellipsis, and drop each parenthetical that carries a reference (an id, PR
    number, hash, date, file, "(from ...)" provenance). Shared by suggest() and
    compose_title()."""
    text = re.sub(r"\s*(?:\.\.\.|\u2026)\s*$", "", text)
    return _PAREN.sub(lambda m: "" if _carries_reference(m.group(0)) else m.group(0), text)


def suggest(title: str) -> Optional[str]:
    """A mechanical starting point for a rewrite, or None when there is none.

    Only safe edits: drop a trailing ellipsis, drop parentheticals that carry a
    reference (an id, PR number, hash, date, file, "(from ...)" provenance), and
    drop a non-verb label when what follows it starts with a verb. It never
    shortens by cutting words: a cut can invert a title ("Do not retire X until
    Y" cut to "Do not retire X"), so a title still too long stays too long.
    """
    if not isinstance(title, str):
        return None
    original = " ".join(title.split())
    text = _tidy(original)
    label = _LABEL.match(text)
    if label is not None and not _label_ok(label.group("label"), text.lower()):
        rest = text[label.end():]
        if _starts_with_verb(rest):
            text = rest[:1].upper() + rest[1:]
    text = " ".join(text.split()).strip(" -:;,")
    if len(text) < 12 or text == original:
        return None
    return text


# --- titles that scripts write (standard rule 5) ------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
# Fewer characters than this of a quoted subject say nothing (the floor suggest()
# and the board sweep's headline helper use too); the head alone is better.
_SUBJECT_MIN = 12
# What a cut can leave dangling at the end of a subject. Only ever stripped at the
# END: a leading "-" is a measurement ("-40% latency"), not decoration.
_DANGLING = " ,;:.-–—(/|…"
# Words a cut leaves hanging ("Fix the export retry for"): dropped from the end
# of a subject that was cut, never from one kept whole.
_HANGING = frozenset(
    "a an the and or but nor for of to in on at by with from as via per into onto "
    "than after before since until while when where is are was were be".split())
# Where a clause ends inside a subject. A leading "-" has no space before it, so
# "-40% latency" is never read as one.
_CLAUSE_BREAKS = (" — ", " – ", " - ", "; ", ": ")


def reference_spans(text: str) -> List[tuple]:
    """Merged (start, end) spans of every token rules 3 and 5 keep out of a
    title, found with the patterns check() uses. goal-description-report.py
    counts the same tokens in descriptions."""
    spans = []
    for rx in (_GOAL_ID, _PR_NUMBER, _HEX_ID, _DATE_TIME, _PASTED):
        spans.extend(m.span() for m in rx.finditer(text))
    spans.extend(m.span() for m in _FILE_NAME.finditer(text)
                 if not _NOT_A_FILE.match(m.group(0)))
    spans.extend(m.span() for m in _SLASHED.finditer(text) if _is_path(m.group(0)))
    merged: List[tuple] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _cut_words(text: str, limit: int) -> str:
    """The whole words of `text` that fit in `limit` characters, minus what the
    cut leaves dangling at the end."""
    if limit <= 0:
        return ""
    if limit >= len(text):
        return text.rstrip(_DANGLING)
    if text[limit] == " ":
        kept = text[:limit]
    else:
        kept = text[:limit].rsplit(" ", 1)[0] if " " in text[:limit] else ""
    kept = kept.rstrip(_DANGLING)
    # A cut that leaves a clause half-said ("... for the importer - make") ends
    # at the last clause break instead, when that keeps at least half the text.
    brk = max(kept.rfind(b) for b in _CLAUSE_BREAKS)
    if brk >= max(_SUBJECT_MIN, len(kept) / 2):
        kept = kept[:brk].rstrip(_DANGLING)
    while kept and kept.rsplit(" ", 1)[-1].lower() in _HANGING:
        kept = kept.rsplit(" ", 1)[0].rstrip(_DANGLING) if " " in kept else ""
    return kept


def compose_title(head: str, subject: Any = "", *, sep: str = " — ",
                  tail: str = "", fallback: Optional[str] = None,
                  config: Optional[Dict[str, Any]] = None) -> str:
    """The title a script files: its fixed `head`, then `sep` and as much of
    `subject` as a title may carry, then `tail` as given. Never raises.

    `head` is the plain action the script owns ("Unblock: deploy",
    "Investigate: blocked goal names no blocker"); the script's tests check it. A script
    that files many open goals at once puts the subject first and its fixed
    words in `tail` ("Investigate:" + subject + " — stranded, PR unmerged"), so
    its titles differ in the first characters (rule 6); it then passes a
    `fallback` for a subject that leaves too little. `subject`
    names the thing, quoted from another record: a goal's title, a post's first
    line, a failure reason. The subject is tidied (one line, no trailing
    ellipsis, no parenthetical that carries a reference), loses leading tags
    that are references ("VERDICT:", a goal id, "Re:"), and is cut before the
    first reference left in it and on a word boundary to fit max_chars. No
    ellipsis is added (rule 1's cut-off tell), and nothing is stripped from the
    front of the words kept. When fewer than _SUBJECT_MIN characters survive,
    the title is `fallback`, else `head`.

    So a script's title never breaks a rule the title alone decides other than
    code-name: a producer cannot start failing to file on the day one of those
    rules refuses. Unlike suggest(), this cuts words. It cuts only the quote, and
    the full subject belongs in the description, where the reader who needs it
    finds it; a filing refused for length is the worse failure. `config`
    defaults to core/config/goal-titles.yaml.
    """
    head = " ".join(str(head or "").split())
    default = " ".join(str(fallback).split()) if fallback else head
    try:
        cfg = _cfg(config) if config is not None else load_config(_PROJECT_ROOT)
        sub = " ".join(_tidy(" ".join(str(subject or "").split())).split())
        for _ in range(4):  # stacked leading tags: "Re: Fwd: ...", "VERDICT: g-1-2 ..."
            spans = reference_spans(sub)
            if not spans or sub[:spans[0][0]].strip():
                break
            rest = sub[spans[0][1]:].lstrip(" :,;|–—")
            sub = (rest[2:] if rest.startswith("- ") else rest).strip()
        spans = reference_spans(sub)
        limit = spans[0][0] if spans else len(sub)
        budget = int(cfg["max_chars"]) - len(head) - len(sep) - len(tail)
        sub = _cut_words(sub, min(limit, budget))
        if len(sub) < _SUBJECT_MIN:
            return default
        return head + sep + sub + tail
    except Exception:  # noqa: BLE001 - a title must never stop a script filing
        return default


def open_sibling_titles(items: Sequence[Dict[str, Any]], *,
                        exclude_id: Optional[str] = None) -> List[str]:
    """Titles of the open goals in a loaded aspirations list (never mutates it)."""
    out: List[str] = []
    for asp in items or ():
        if not isinstance(asp, dict):
            continue
        for g in asp.get("goals") or ():
            if not isinstance(g, dict) or g.get("id") == exclude_id:
                continue
            if str(g.get("status") or "pending") in _TERMINAL:
                continue
            t = g.get("title")
            if isinstance(t, str) and t.strip():
                out.append(t)
    return out


def load_config(project_root) -> Dict[str, Any]:
    """core/config/goal-titles.yaml merged over DEFAULTS. Never raises: a
    missing file is the defaults (warn-only); an unreadable one is the defaults
    plus one stderr line, so a broken file never turns refusals on or off
    silently."""
    path = Path(project_root) / "core" / "config" / "goal-titles.yaml"
    try:
        from _yaml_load import safe_load  # type: ignore
        with open(path, "r", encoding="utf-8") as f:
            doc = safe_load(f) or {}
    except FileNotFoundError:
        return dict(DEFAULTS)
    except Exception as exc:  # noqa: BLE001 - read/parse error: defaults
        print(f"[goal-title] WARN: {path.name} unreadable "
              f"({type(exc).__name__}); using warn-only defaults", file=sys.stderr)
        return dict(DEFAULTS)
    if not isinstance(doc, dict):
        print(f"[goal-title] WARN: {path.name} is not a mapping; using warn-only "
              f"defaults", file=sys.stderr)
        return dict(DEFAULTS)
    cfg = dict(DEFAULTS)
    if isinstance(doc.get("enabled"), bool):
        cfg["enabled"] = doc["enabled"]
    for key in ("max_chars", "lookalike_chars"):
        val = doc.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            cfg[key] = val
    refuse = doc.get("refuse_rules") or []
    if isinstance(refuse, list):
        unknown = [r for r in refuse if r not in RULE_IDS]
        if unknown:
            print(f"[goal-title] WARN: {path.name} refuse_rules names unknown "
                  f"rule(s) {unknown}; they are ignored", file=sys.stderr)
        cfg["refuse_rules"] = tuple(r for r in refuse if r in RULE_IDS)
    return cfg


def fix(rule: str, config: Optional[Dict[str, Any]] = None) -> str:
    """The fix a warning offers for one rule id (KeyError on an unknown id)."""
    return _RULE_FIX[rule].format(**_cfg(config))


def _render(title: str, findings: List[Dict[str, Any]], suggestion: Optional[str],
            refusing: List[str], cfg: Dict[str, Any], site: str) -> str:
    shown = " ".join(title.split())
    shown = shown if len(shown) <= 70 else shown[:69] + "\u2026"
    head = ("REFUSED" if refusing else "warning")
    lines = [f"[goal-title] {head}: {shown!r} breaks the goal-title standard "
             f"(core/config/conventions/goal-titles.md):"]
    for f in findings:
        mark = " [refuses]" if f["rule"] in refusing else ""
        lines.append(f"  - {f['rule']}{mark}: {f['detail']}; {fix(f['rule'], cfg)}")
    if suggestion:
        lines.append(f"  Suggested start: {suggestion!r}")
    if refusing:
        lines.append("  Rewrite the title, or pass --override-title \"<why>\" "
                     "to write it anyway (logged).")
    else:
        lines.append(f"  Warning only: the {site} went through.")
    return "\n".join(lines)


def evaluate(title: str, *, sibling_titles: Iterable[str] = (),
             config: Optional[Dict[str, Any]] = None, override: Optional[str] = None,
             site: str = "add-goal", source: Optional[str] = None,
             origin_signal: Optional[str] = None, goal_id: Optional[str] = None,
             meta_dir=None) -> Dict[str, Any]:
    """Check one title, decide, and log ONE firing. Never raises.

    Returns {"decision": noop|pass|block|override|off|fail_open,
             "refuse": bool, "findings": [...], "refusing_rules": [...],
             "message": str|None, "suggestion": str|None}.
    `refuse` is True only when a rule in refuse_rules fired and no override
    was given; the caller then refuses the write with `message`.
    """
    cfg = _cfg(config)
    if not cfg.get("enabled", True):
        return {"decision": "off", "refuse": False, "findings": [],
                "refusing_rules": [], "message": None, "suggestion": None}
    try:
        findings = check(title, sibling_titles=sibling_titles, config=cfg)
        rules = [f["rule"] for f in findings]
        refusing = [r for r in rules if r in set(cfg.get("refuse_rules") or ())]
        if not findings:
            decision = "noop"
        elif refusing and override:
            decision = "override"
        elif refusing:
            decision = "block"
        else:
            decision = "pass"
        suggestion = suggest(title) if findings else None
        message = (_render(title, findings, suggestion,
                           refusing if decision == "block" else [], cfg, site)
                   if findings else None)
        _log(decision, site=site, rules=rules, title=title, source=source,
             origin_signal=origin_signal, goal_id=goal_id, override=override,
             meta_dir=meta_dir)
        return {"decision": decision, "refuse": decision == "block",
                "findings": findings, "refusing_rules": refusing,
                "message": message, "suggestion": suggestion}
    except Exception as exc:  # noqa: BLE001 - fail open, and loudly
        err = f"{type(exc).__name__}: {exc}"
        print(f"[goal-title] WARN: check raised, write proceeds unchecked: {err}",
              file=sys.stderr)
        _log("fail_open", site=site, rules=[], title=title, source=source,
             origin_signal=origin_signal, goal_id=goal_id, override=None,
             meta_dir=meta_dir, error=err)
        return {"decision": "fail_open", "refuse": False, "findings": [],
                "refusing_rules": [], "message": None, "suggestion": None,
                "error": err}


def _log(decision: str, *, site: str, rules: List[str], title: Any,
         source: Optional[str], origin_signal: Optional[str],
         goal_id: Optional[str], override: Optional[str], meta_dir,
         error: Optional[str] = None) -> None:
    """One gate-firings record. Best-effort: _gate_log.log never raises."""
    try:
        import _gate_log  # type: ignore
        text = title if isinstance(title, str) else ""
        _gate_log.log(
            GATE_ID, decision,
            caller=f"aspirations_write:{site}",
            trigger_matched=",".join(rules) or None,
            payload=text,
            override_reason=override if decision == "override" else None,
            gate_error=error,
            extra={"rules": rules, "title": text[:160], "chars": len(text),
                   "site": site, "source": source, "goal_id": goal_id,
                   "origin_signal": (str(origin_signal)[:80]
                                     if origin_signal else None)},
            meta_dir=Path(meta_dir) if meta_dir is not None else None,
        )
    except Exception:  # noqa: BLE001 - telemetry never breaks a write
        pass
