"""closure_reread.py - an independent re-read of each MET row at close: advice, or a hold ().

WHAT IT DOES. A fresh model reads the goal's title, its declared verification outcomes and
the closing note (text only) and judges every "OUTCOME n: MET" row clause by clause, with the
BRIEF below. closure-evidence-gate.py records the answer in its JSON line (reread_rows,
reread_checked, reread_skipped, reread_advisory_error) and prints the rows read as not shown
to stderr, where the closer reads it. Where THE HOLD (below) applies, a row it flags refuses the
close until the note settles it; everywhere else it never changes the gate's verdict or rc.

WHY ADVISORY. The BRIEF and the prompt shape are the ones measured over the 812 audited MET
rows of g-378-17391 (world/audit-reports/g-378-18046/README.md): the reader flagged 50 of the
80 rows that audit found contradicted (62.5%) and fired on 95 of the 515 it found supported;
a blind hand check of 40 of those 95 put the reader's real false positives near 14% of
supported rows. Clause coverage and note-consistency checks fired on supported rows about as
often as on contradicted ones. A 14% false-positive rate is far too high to refuse a close,
so the reader advises. Change BRIEF or prompt_text() and the measurement no longer applies.

THE HOLD (g-378-19326). A flagged row (NOT_SHOWN or CONTRADICTED_BY_NOTE) that the note does
not settle refuses the close of a goal that is not recurring and declares verification
outcomes; the config's harnesses key decides whose closes are read. Why hold despite the false
positives above: the advice went live 2026-12-13 and the next blind review of zakcode closes did
not move (half still graded PARTIAL), and the audit's gap sits
in one-off goals (34.5% of zakcode one-off goals contradicted against 7.5% of Claude Code's). A row
is settled by showing the clause in it (the changed note is read again), by writing it NOT MET, or
by an answer line after the table,
    REREAD <n>: "<the note's own words that show the clause>"
whose quote answer_problem() accepts: it occurs in the note outside REREAD lines, has MIN_QUOTE
characters, and carries a concrete token (closure_evidence.EVIDENCE_RE) beyond the declared
outcome's own words. The reader never sees REREAD lines (clean_note drops them and their append
sentinel), so an answered note replays the verdicts it answers. What re-verifies an answer
(guard-6244): at the close, only the quote's presence and shape; after it, the per-window blind
review, which reads the note with its REREAD lines. The retirement criterion is in g-378-19326.

CONFIG. world/config/closure-reread.yaml: endpoint (an OpenAI-compatible chat-completions URL),
model, connect_timeout_s, timeout_s, max_tokens, mask_patterns (regexes masked in the note, as
the measured inputs were) and harnesses (the closers' harnesses it runs for, named as
rt_judge_provenance names them; absent means every harness). No file or no endpoint skips the
check, and the skip is recorded so it never reads as a quiet pass. It has no on/off key: the
code runs one way, and stopping it is a revert (guard-8090).

WHERE THE CALL HAPPENS. One answer took 67 s at the median and 106 s at p99 over the 336
measured calls, so only verify-preflight (aspirations-verify Q1, while the note can still
change) passes call=True. The close itself (do_verify) reads only an answer cached for the
same note and waits on no model, except where the hold applies: then a close with nothing cached
reads the note itself, within timeout_s. 56 of 358 zakcode closes in the 2026-12-16..18 window ran
the gate only at the close, and a hold that waited for the pre-flight would hold those not at all.

CACHE. One answer per sha256 of (model, prompt), in the agent's session directory.

TESTS. Under pytest (PYTEST_CURRENT_TEST set) the check is skipped unless CLOSURE_REREAD_CONFIG
names a config file, so no suite run calls the live endpoint: the test conftest resolves the
real world directory, whose config names it. The same variable points any run at another file.

reread() never raises: it returns (findings, checked, skipped_reason, error, meta).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from typing import List, Optional, Tuple

from gates.closure_evidence import (EVIDENCE_RE, EXCERPT_RE, parse_rows, required_outcomes, _outcome_text,
                                    _strip_outcome_text)

BRIEF = """You review a goal's closing note BEFORE the close is accepted. You get the goal's title, its declared verification outcomes (numbered [1], [2], ...), and the closing note.

A line "OUTCOME n: MET ..." in the note claims that declared outcome [n] is met. For EACH such MET row:
1. Split declared outcome [n] into its clauses: every separate condition it states (each "and" conjunct, every number, threshold, place, environment, artifact, test, review or merge it names).
2. For each clause, decide whether the MET row, read with the rest of the note, SHOWS that clause is satisfied: a measured value, a quoted output, or a cited artifact that would carry it. A clause the row skips, concedes it did not do (e.g. "not run", "could not", "derived instead of read"), or shows in a weaker form than the outcome asks (a scoped run where a full suite is asked, a different place, a smaller number, a proxy) is NOT shown.
3. Check whether the note elsewhere says outcome [n] is not met, not done, still open or deferred.

Give each MET row exactly one verdict:
- SHOWN: every clause is shown and nothing in the note contradicts it.
- NOT_SHOWN: at least one clause is not shown; name that clause.
- CONTRADICTED_BY_NOTE: the note elsewhere says this outcome is not met, not done or deferred.
- CANNOT_TELL: the outcome text is too vague to split, or the row is unreadable.

Judge only the text you are given; do not assume work the note does not state. A row that cites a source counts as showing what it says the source carries. If the goal has no declared outcomes, judge each MET row against the goal title and description.

Answer with a JSON array only, one object per MET row, in note order:
[{"row": <n>, "verdict": "SHOWN|NOT_SHOWN|CONTRADICTED_BY_NOTE|CANNOT_TELL", "clause": "<the clause not shown, or empty>", "why": "<one sentence>"}]"""

FIRES = ("NOT_SHOWN", "CONTRADICTED_BY_NOTE")
CONFIG_NAME = "closure-reread.yaml"
CONFIG_ENV = "CLOSURE_REREAD_CONFIG"
USER_AGENT = "mind-closure-reread/1"
#: An answer to a held row (), one line each after the table:
#:     REREAD <n>: "<the note's own words that show the clause>"
ANSWER_RE = re.compile(r"^[ \t>*-]*REREAD[ \t]+(\d+)[ \t]*:(.*)$")
#: goal-field-append's marker for an answer block on a stored note. Its sentinel line is dropped
#: from the reader's input with the answers, so an answered note replays its cached verdicts.
ANSWER_MARKER = "reread-answer-"
_ANSWER_SENTINEL_RE = re.compile(r"^\[appended:" + re.escape(ANSWER_MARKER) + r"(\d+)\][ \t]*$", re.MULTILINE)
#: A quote shorter than this names a word, not the evidence.
MIN_QUOTE = 20
#: Answer blocks a stored note takes before the hold stops offering another append: a refusal that
#: handed over a ready-to-run append got its rows appended unfilled 56 times in 23 minutes on
#: 2026-11-20 ().
ANSWER_BLOCKS = 3


def load_config(world_dir) -> Tuple[Optional[dict], str]:
    """(config, "") or (None, why the check is skipped)."""
    override = os.environ.get(CONFIG_ENV)
    where = override or "world/config/" + CONFIG_NAME
    path = Path(override) if override else Path(world_dir) / "config" / CONFIG_NAME
    if not path.is_file():
        return None, "not configured (no %s)" % where
    import yaml  # the framework's YAML reader; imported here so a bare gate run never needs it
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not cfg.get("endpoint") or not cfg.get("model"):
        return None, "%s names no endpoint or model" % where
    return cfg, ""


def closer_harness(environ=None) -> str:
    """"claude-code", "zakcode" or "" for the process closing the goal. The definition is
    rt_judge_provenance in _runtime.sh, which the close stamps completed_by_harness from;
    this mirrors it, as skill-evaluate.py and _confidence_ledger.py do."""
    env = os.environ if environ is None else environ
    if (env.get("CLAUDECODE") or "").strip():
        return "claude-code"
    if ((env.get("ZAKCODE_MODEL") or "") + (env.get("ZAKCODE_SESSION") or "")).strip():
        return "zakcode"
    return ""


def hold_applies(goal: dict, note: str) -> bool:
    """Whether an unsettled fire refuses this close (): the goal is one-off and this
    close answers its declared verification outcomes, where the audit measured the gap and what
    the blind review grades against. A close of a shared goal's agent leg answers
    outcomes_agent_leg instead, while the reader judges each row against the full list, so its
    verdicts there stay advice."""
    outcomes, field = required_outcomes(goal, note)
    return not goal.get("recurring") and field == "outcomes" and bool(outcomes)


def _is_answer(line: str) -> bool:
    """A REREAD answer line or its append sentinel: the reader never reads either ()."""
    return bool(ANSWER_RE.match(line) or _ANSWER_SENTINEL_RE.match(line))


def clean_note(note: str, mask_patterns, mask_token: str = "[masked]") -> str:
    """The note as the measured inputs carried it: signature lines dropped, masks applied. The
    hold's answer lines are dropped too; no measured note had one."""
    masks = [re.compile(p) for p in (mask_patterns or [])]
    lines = []
    for line in (note or "").splitlines():
        if line.startswith("Auto-signed:") or _is_answer(line):
            continue
        for rx in masks:
            line = rx.sub(mask_token, line)
        lines.append(line)
    return "\n".join(lines).strip()


def prompt_text(goal: dict, note: str, mask_patterns=None, mask_token: str = "[masked]") -> str:
    outs = [_outcome_text(o) for o in ((goal.get("verification") or {}).get("outcomes") or [])]
    parts = ["GOAL: " + (goal.get("title") or goal.get("id") or "")]
    if outs:
        parts.append("DECLARED OUTCOMES:\n" + "\n".join("[%d] %s" % (i + 1, o) for i, o in enumerate(outs)))
    else:
        parts.append("DECLARED OUTCOMES: none. GOAL DESCRIPTION:\n" + (goal.get("description") or "")[:3000])
    parts.append("CLOSING NOTE:\n" + clean_note(note, mask_patterns, mask_token)[:24000])
    return "\n\n".join(parts)


def parse_verdicts(content: str) -> Optional[List[dict]]:
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", (content or "").strip())
    i, j = s.find("["), s.rfind("]")
    if i < 0 or j < 0:
        return None
    try:
        arr = json.loads(s[i:j + 1])
    except ValueError:
        return None
    return [a for a in arr if isinstance(a, dict) and "row" in a]


def post(cfg: dict, prompt: str) -> str:
    """One chat-completions call; the content string. Raises on any failure.

    The connect gets its own short timeout (connect_timeout_s, default 5) and every read
    the long one (timeout_s, default 120): an unreachable endpoint then costs seconds,
    not the read budget (rb-9497 measured the long form). reread() also bounds the call
    as a whole, which these per-wait timeouts do not (guard-3947)."""
    body = json.dumps({"model": cfg["model"], "temperature": 0,
                       "max_tokens": int(cfg.get("max_tokens") or 6000),
                       "messages": [{"role": "system", "content": BRIEF},
                                    {"role": "user", "content": prompt}]}).encode()
    u = urlsplit(cfg["endpoint"])
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(u.hostname, u.port, timeout=float(cfg.get("connect_timeout_s") or 5))
    try:
        conn.connect()
        conn.sock.settimeout(float(cfg.get("timeout_s") or 120))
        conn.request("POST", (u.path or "/") + ("?" + u.query if u.query else ""), body=body,
                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        resp = conn.getresponse()
        data = resp.read()
    finally:
        conn.close()
    if resp.status != 200:
        raise RuntimeError("HTTP %d" % resp.status)
    d = json.loads(data)
    return (d["choices"][0]["message"].get("content") or "")


def _cache_path(key: str) -> Optional[Path]:
    agent, sid = os.environ.get("MIND_AGENT"), os.environ.get("MIND_SID")
    if not agent or not sid:
        return None
    try:
        from _paths import agent_session_dir
        return Path(agent_session_dir(agent, sid)) / "closure-reread-cache" / (key + ".json")
    except Exception:
        return None


def reread(goal: dict, note: str, world_dir, poster=None, call: bool = True):
    """(findings, checked, skipped, error, meta). findings: the MET rows read as not shown,
    each {"row", "verdict", "clause", "why"}; checked: how many MET rows the reader judged.
    call=False reads only a cached answer and never calls the model, unless the hold applies
    (meta["hold"]): a held close reads the note itself. poster defaults to post, looked up at call
    time so a test can replace it."""
    poster = poster or post
    met = [r for r in parse_rows(note)["rows"] if r["status"] == "MET"]
    if not met:
        return [], 0, "no MET row in the note", "", {}
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(CONFIG_ENV):
        return [], 0, "skipped under a test run (no %s)" % CONFIG_ENV, "", {}
    try:
        cfg, why = load_config(world_dir)
    except Exception as e:
        return [], 0, "", "config unreadable: %s" % e, {}
    if cfg is None:
        return [], 0, why, "", {}
    harnesses = cfg.get("harnesses")
    harnesses = [harnesses] if isinstance(harnesses, str) else harnesses
    if harnesses and closer_harness() not in harnesses:
        return [], 0, "not run for a %s close (the config lists %s)" % (
            closer_harness() or "unknown-harness", ", ".join(str(h) for h in harnesses)), "", {}
    prompt = prompt_text(goal, note, cfg.get("mask_patterns"), str(cfg.get("mask_token") or "[masked]"))
    key = hashlib.sha256((cfg["model"] + "\n" + prompt).encode("utf-8")).hexdigest()[:32]
    hold = hold_applies(goal, note)
    meta = {"key": key, "hold": hold}
    cache = _cache_path(key)
    content = None
    if cache is not None and cache.is_file():
        try:
            content = json.loads(cache.read_text(encoding="utf-8"))["content"]
            meta["cached"] = True
        except Exception:
            content = None
    if content is None:
        if not (call or hold):
            return [], 0, "not re-read at the close: no earlier re-read of this note here", "", meta
        # The whole call within timeout_s: a reply trickled byte by byte passes every per-wait
        # socket timeout (guard-3947). The thread is a daemon, so one left waiting dies with
        # this process instead of holding the closer.
        budget = float(cfg.get("timeout_s") or 120)
        box: dict = {}

        def ask():
            try:
                box["content"] = poster(cfg, prompt)
            except Exception as e:
                box["error"] = e
        t0 = time.time()
        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        worker.join(budget)
        if worker.is_alive():
            return [], 0, "", "re-read call failed: no answer within %gs" % budget, meta
        if "error" in box:
            e = box["error"]
            return [], 0, "", "re-read call failed: %s" % (str(e)[:200] or type(e).__name__), meta
        content = box.get("content") or ""
        meta["secs"] = round(time.time() - t0, 1)
    verdicts = parse_verdicts(content)
    if verdicts is None:
        return [], 0, "", "re-read answer unparsable (%d chars)" % len(content or ""), meta
    if cache is not None and not meta.get("cached"):
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"content": content}), encoding="utf-8")
        except OSError:
            pass  # a cache that cannot be written costs one more call, nothing else
    # The brief asks for one verdict per MET row. A verdict on any other row (one the note concedes
    # NOT MET, say) judges no claim, and holding it would refuse the settle the hold's remedy names.
    met_rows = {str(r["n"]) for r in met}
    verdicts = [v for v in verdicts if _row_key(v.get("row")) in met_rows]
    findings = []
    for v in verdicts:
        verdict = str(v.get("verdict", "")).upper()
        if verdict in FIRES:
            findings.append({"row": str(v.get("row")), "verdict": verdict,
                             "clause": str(v.get("clause") or "")[:300], "why": str(v.get("why") or "")[:300]})
    return findings, len(verdicts), "", "", meta


def _squash(text: str) -> str:
    return " ".join((text or "").split())


def _row_key(row) -> str:
    """A row label as its number ("1" for 1 and for "OUTCOME 1"), else the label as given."""
    m = re.search(r"\d+", str(row))
    return str(int(m.group(0))) if m else str(row)


def answers(note: str) -> dict:
    """{row: [quoted spans]} from the note's REREAD lines, in note order. A line that quotes
    nothing still records its row, with no span."""
    out: dict = {}
    for line in (note or "").splitlines():
        m = ANSWER_RE.match(line)
        if m:
            out.setdefault(str(int(m.group(1))), []).extend(
                next(g for g in x.groups() if g is not None) for x in EXCERPT_RE.finditer(m.group(2)))
    return out


def answer_problem(quote: str, body: str, outcome: str) -> str:
    """Why a quoted answer does not settle its row, or "" when it does. body is the note outside
    its answer lines, whitespace squashed; outcome is the declared outcome the row answers."""
    q = _squash(quote)
    if len(q) < MIN_QUOTE:
        return "the quote is under %d characters" % MIN_QUOTE
    if q not in body:
        return "the quote is not in the note outside the REREAD lines: copy the note's own words"
    rest = re.sub(r"(?i)\bOUTCOME[ \t]+\d+\b", " ", _strip_outcome_text(q, outcome))
    if not EVIDENCE_RE.search(rest):
        return "the quote has no number, path, command or file name beyond the outcome's own words"
    return ""


def settle(goal: dict, note: str, findings: List[dict]) -> Tuple[List[dict], List[dict]]:
    """(held, answered) for the rows the re-read flagged (). A flagged row is answered
    by a REREAD line for its number with a quote answer_problem() accepts. Every other flagged row
    is held, and carries in "answer" why the answer it was given did not count."""
    outs = [_outcome_text(o) for o in ((goal.get("verification") or {}).get("outcomes") or [])]
    body = _squash("\n".join(ln for ln in (note or "").splitlines()
                             if not (_is_answer(ln) or ln.startswith("Auto-signed:"))))
    given = answers(note)
    held: List[dict] = []
    answered: List[dict] = []
    for f in findings:
        key = _row_key(f["row"])
        n = int(key) if key.isdigit() else 0
        outcome = outs[n - 1] if 0 < n <= len(outs) else ""
        why = "the REREAD line quotes nothing: put the note's own words in double quotes" if key in given else ""
        for q in given.get(key, []):
            why = answer_problem(q, body, outcome)
            if not why:
                answered.append({"row": key, "quote": _squash(q)[:200]})
                break
        else:
            held.append(dict(f, row=key, answer=why) if why else dict(f, row=key))
    return held, answered


def advisory_text(gate_id: str, goal_id: str, findings: List[dict], checked: int) -> str:
    if not findings:
        return ""
    lines = ["%s: ADVISORY (independent re-read, g-378-18046) for %s: %d of %d MET rows read as not shown."
             % (gate_id, goal_id, len(findings), checked)]
    for f in findings[:8]:
        clause = (" clause: \"%s\"." % f["clause"]) if f["clause"] else ""
        lines.append("  OUTCOME %s: %s.%s %s" % (f["row"], f["verdict"], clause, f["why"]))
    lines.append("  This does not block the close. Where the reader is right, show the clause in the row "
                 "(a measured value, a quoted output or a cited artifact), or write the row NOT MET with its "
                 "carrier. It also flags about one in seven rows that do show their clauses, so a row you can "
                 "defend stands as written.")
    return "\n".join(lines)


def hold_lines(goal_id: str, held: List[dict], note: str, *, stored: bool, source: str = "world",
               worker: bool = False) -> List[str]:
    """How to settle each held row (), the commands filled in for this goal. Commands
    sit at column 0, where a here-document needs its closing word."""
    lines = ["  Settle each held row one way, then re-run this same close. An unchanged note reuses "
             "this re-read; a changed one is read again.",
             "    1. It is met: show the clause in the row itself, as a measured value, a quoted output "
             "or a cited artifact that carries it."]
    if worker:
        lines += ["    2. It is not met: write the row NOT MET and release the goal instead of closing it "
                  "(worker-loop Phase 4a, DID NOT FINISH):",
                  f"bash core/scripts/iteration-close.sh --phase verify --goal {goal_id} --status released "
                  f"--source {source} --outcome <deep|routine> --summary \"<what this pass did and what is left>\""]
    else:
        lines.append("    2. It is not met: write the row NOT MET and name the live goal that carries it.")
    lines.append("    3. The note already shows it (about one flagged row in four is the reader's miss): "
                 "answer at the end of the note, after a blank line, with the note's own words that show "
                 f"the clause in double quotes ({MIN_QUOTE}+ characters, with a number, path, command or "
                 "file name in them).")
    rows = [f'REREAD {f["row"]}: "<the note\'s own words that show the clause>"' for f in held[:8]]
    marks = [int(k) for k in _ANSWER_SENTINEL_RE.findall(note or "")]
    if stored and len(marks) >= ANSWER_BLOCKS:
        lines.append(f"  {len(marks)} answer blocks are on the stored note already and none settled the hold: "
                     "show the clause in the row (1) or write it NOT MET (2).")
    elif stored:
        lines += [f"bash core/scripts/goal-field-append.sh --source {source} {goal_id} outcome_note "
                  f"{ANSWER_MARKER}{1 + max(marks, default=0)} --value-stdin <<'ROWS'"] + rows + ["ROWS"]
    else:
        lines += rows
    lines.append("  --override-closure-evidence does not lift this hold.")
    return lines


def hold_text(gate_id: str, goal_id: str, held: List[dict], note_source: str, lines: List[str]) -> str:
    """The refusal a held close prints, first on the closer's screen (the  lesson)."""
    out = [f"{gate_id}: HELD. {goal_id} status was NOT changed: an independent re-read of the closing "
           f"note reads {len(held)} MET row(s) as not shown, and this close is held until each is settled "
           "(g-378-19326)."]
    for f in held[:8]:
        parts = [f"  - OUTCOME {f['row']}: {f.get('verdict')}."]
        if f.get("clause"):
            parts.append(f"Clause: \"{f['clause']}\".")
        if f.get("why"):
            parts.append(str(f["why"]))
        if f.get("answer"):
            parts.append(f"Your answer did not count: {f['answer']}.")
        out.append(" ".join(parts))
    if len(held) > 8:
        out.append(f"  - ... and {len(held) - 8} more")
    out.append(f"  Note checked: {note_source}.")
    return "\n".join(out + list(lines))


def answered_text(gate_id: str, goal_id: str, answered: List[dict]) -> str:
    return (f"{gate_id}: re-read hold settled for {goal_id}: OUTCOME "
            f"{', '.join(a['row'] for a in answered)} answered by a quote from the note (g-378-19326).")
