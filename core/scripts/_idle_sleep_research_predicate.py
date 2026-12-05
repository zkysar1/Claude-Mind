"""Predicate for idle-sleep-research-gate (single source of truth).

What it refuses: under the Zak-Code harness, an IDLE sleep taken before any research has started since the
Mind's last idle sleep -- ``interruptible-sleep.sh N`` run bare or with ``DRY_SLEEP=1``, or a plain ``sleep N`` --
when the idle seconds since the last research would reach LIMIT_S (300). What it records, in a per-session
ledger: every research-topic skill call (the evidence) and every idle sleep it lets through.

Why (measured 2026-12-02, g-374-16861): in one resident run (a Mind started on a stated purpose, with nobody
watching it) three idle sleeps of 599, 600 and 549 s took 1,748 of its 3,177 s active span (55%), and the
research step the all-blocked handler orders before any backoff (B4, the research-topic skill) never ran in
26 skill loads. The handler is a skill body: it loaded once, 18 s before a compaction, and was out of the
window for the next two sleeps, so a prose step cannot be what makes research come first. This gate sits
where the sleep call itself passes, which a compaction cannot remove.

The rule, in the order a ledger is read: a research entry resets the idle seconds to 0 and marks "researched";
a sleep adds its seconds and clears the mark. A sleep of FLOOR_S (60) or more passes when the mark is set or
when the idle seconds plus its own stay under LIMIT_S. So the first long sleep needs research; after research
ONE sleep of any length passes and the next needs research again; and two 299 s sleeps cannot be strung
together to go round the limit (the second one's total reaches 300). A sleep under FLOOR_S is a poll:
neither refused nor counted.

Why only under Zak-Code: the resident is served by that harness. The markers are the ones
hook_dispatch.detect_semantics reads: Claude Code exports CLAUDECODE, Zak-Code exports ZAKCODE_SESSION.
Neither marker, or both: unknown harness, approve.

What it lets through: a sleep carrying a registered wait of its own (``EXTERNAL_WAIT=1`` for a wait on an
external run while a goal is held, ``QUIESCENCE_SLEEP=1``, which the quiescence gate approves); a worker Body
(``export BODY_ROLE=worker;`` in the command, which bash-agent-inject writes in front of every worker call,
or BODY_ROLE in the environment) and a sub-agent; a sleep carrying ``IDLE_RESEARCH_OK=<why>`` (recorded, and
counted as idle seconds); a call with no session id; a ledger folder that cannot be written (a gate that
cannot record research must not refuse); and the fifth try after MAX_DENIES refusals in a row (a recorder that
never sees the skill call would otherwise wedge the loop).

NOT covered, stated so a pass is not over-read: a sleep inside ``bash -c '...'``, ``ssh ...`` or a script;
seconds the command does not spell out (``$((10*60))``, a variable set in an earlier call); ScheduleWakeup;
a blocking TaskOutput on a background job; and the ``EXTERNAL_WAIT=1`` prefix on an idle sleep, which the
deny names only for the case it is for. The census's --sleeps reading (transcript_census.py) is the detective:
it counts what actually happened, whatever this predicate saw.

Every error path returns None (fail open): a broken predicate must approve.
"""

import json
import os
import re
import time
from pathlib import Path

try:
    from _leading_wildcard_grep_predicate import (
        _DURATION_RE,
        _ENV_ASSIGN_RE,
        _PREFIX_WORDS,
        _expand,
        _record_assignments,
        _simple_commands,
        _strip_heredoc_bodies,
        _strip_redirects,
        _tokenize,
        _tool_name,
    )
except Exception:  # pragma: no cover - fail open, never break the hook
    _tokenize = None

OVERRIDE = "IDLE_RESEARCH_OK="
WORKER_MARKER = "export BODY_ROLE=worker;"
SLEEP_SCRIPT = "interruptible-sleep.sh"
# Callers that register their own wait (guard-1230): an idle sleep is neither of these.
REGISTERED_WAITS = ("EXTERNAL_WAIT", "QUIESCENCE_SLEEP")
RESEARCH_SKILLS = frozenset({"research-topic"})
LIMIT_S = 300
FLOOR_S = 60
MAX_DENIES = 4
TAIL_BYTES = 16384
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_SHELLS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
_OPERAND_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd]?)$")
_FORM_TEXT = {
    "bare": "a bare interruptible-sleep.sh",
    "dry": "a DRY_SLEEP interruptible-sleep.sh",
    "plain": "a plain sleep",
}


def harness_is_zakcode(environ):
    return bool((environ.get("ZAKCODE_SESSION") or "").strip()) and not (environ.get("CLAUDECODE") or "").strip()


def _seconds(token):
    """Seconds a sleep operand names ('600', '10m', '1.5h'), or None when it is not a plain number."""
    m = _OPERAND_RE.match(token or "")
    return float(m.group(1)) * _UNIT_S[m.group(2) or "s"] if m else None


def idle_sleeps(command):
    """[(form, seconds), ...] for each idle sleep ``command`` makes: form is 'bare', 'dry' or 'plain'.

    Only an INVOKED sleep counts: reading the script (sed, grep, cat), naming it in an echo or a heredoc body,
    or a syntax check (``bash -n``, no operand) does not. A sleep with a registered wait of its own, or with
    seconds the command does not spell out, is left out.
    """
    found = []
    if not command or not isinstance(command, str) or _tokenize is None:
        return found
    tokens = _tokenize(_strip_heredoc_bodies(command))
    if not tokens:
        return found
    variables = {}
    for cmd in _simple_commands(tokens):
        cmd = _strip_redirects(cmd)
        if not cmd:
            continue
        _record_assignments(cmd, variables)
        env = {}
        i = 0
        while i < len(cmd):
            tok = cmd[i]
            if _ENV_ASSIGN_RE.match(tok):
                name, _, value = tok.partition("=")
                env[name] = _expand(value, variables)
            elif not (tok in _PREFIX_WORDS or tok.startswith("-") or _DURATION_RE.match(tok)):
                break
            i += 1
        if i >= len(cmd):
            continue
        head = _tool_name(cmd[i])
        args = [_expand(t, variables) for t in cmd[i + 1:]]
        if head == "sleep":
            operands = [_seconds(a) for a in args if not a.startswith("-")]
            if operands and all(s is not None for s in operands):
                found.append(("plain", sum(operands)))
            continue
        script_args = None
        if head in _SHELLS:
            j = 0
            while j < len(args) and args[j].startswith("-"):
                j += 1
            if j < len(args) and _tool_name(args[j]) == SLEEP_SCRIPT:
                script_args = args[j + 1:]
        elif head == SLEEP_SCRIPT:
            script_args = args
        if not script_args:
            continue
        seconds = _seconds(script_args[0])
        if seconds is None:
            continue
        if any(env.get(n) == "1" or variables.get(n) == "1" for n in REGISTERED_WAITS):
            continue
        found.append(("dry" if env.get("DRY_SLEEP") == "1" else "bare", seconds))
    return found


def is_research_skill(tool_input):
    """True when a Skill call starts one of RESEARCH_SKILLS (a leading slash, a plugin prefix and case are ignored)."""
    if not isinstance(tool_input, dict):
        return False
    name = str(tool_input.get("skill") or tool_input.get("name") or "").strip().lstrip("/").strip().lower()
    return name.split(":")[-1] in RESEARCH_SKILLS


def ledger_path(sid, environ):
    """The ledger file of one session, or None when there is no session id."""
    if not sid or not isinstance(sid, str):
        return None
    base = environ.get("IDLE_RESEARCH_LEDGER_DIR") or str(
        Path(__file__).resolve().parents[2] / "core" / "logs" / "idle-research")
    return os.path.join(base, re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:80] + ".jsonl")


def _writable(path):
    folder = os.path.dirname(path)
    try:
        os.makedirs(folder, exist_ok=True)
        return os.access(folder, os.W_OK)
    except OSError:
        return False


def read_entries(path):
    """The ledger's entries, oldest first, from its last TAIL_BYTES; a line that does not parse is skipped."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = raw.split("\n")
    if size > TAIL_BYTES:
        lines = lines[1:]  # the first line of a cut tail is partial
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _append(path, entry, now=None):
    entry["t"] = round(time.time() if now is None else now, 1)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")


def decide(seconds, entries):
    """None when a sleep of ``seconds`` passes, else the finding (idle seconds so far and the limit)."""
    idle, researched = 0.0, False
    for entry in entries:
        kind = entry.get("k")
        if kind == "research":
            idle, researched = 0.0, True
        elif kind in ("sleep", "override", "valve"):
            idle, researched = idle + float(entry.get("s") or 0), False
    if researched or idle + seconds < LIMIT_S:
        return None
    return {"idle": int(idle), "limit": LIMIT_S}


def _trailing_denies(entries):
    count = 0
    for entry in reversed(entries):
        if entry.get("k") != "deny":
            break
        count += 1
    return count


def record_research(sid, environ, now=None):
    """Note that research started (a research-topic skill call). Fail open."""
    try:
        path = ledger_path(sid, environ)
        if path and harness_is_zakcode(environ) and _writable(path):
            _append(path, {"k": "research"}, now)
    except Exception:
        pass


def check(command, sid, environ, now=None):
    """The finding when ``command`` is a refused idle sleep, else None. Records an idle sleep that passes."""
    try:
        if not harness_is_zakcode(environ) or not isinstance(command, str) or "sleep" not in command:
            return None
        if WORKER_MARKER in command or (environ.get("BODY_ROLE") or "").strip() == "worker":
            return None
        sleeps = [(form, s) for form, s in idle_sleeps(command) if s >= FLOOR_S]
        path = ledger_path(sid, environ)
        if not sleeps or path is None or not _writable(path):
            return None
        seconds = sum(s for _, s in sleeps)
        entries = read_entries(path)
        if OVERRIDE in command:
            _append(path, {"k": "override", "s": seconds}, now)
            return None
        finding = decide(seconds, entries)
        if finding is None:
            _append(path, {"k": "sleep", "s": seconds}, now)
            return None
        if _trailing_denies(entries) >= MAX_DENIES:
            _append(path, {"k": "valve", "s": seconds}, now)
            return None
        _append(path, {"k": "deny", "s": seconds}, now)
        finding.update(form=sleeps[0][0], seconds=int(seconds))
        return finding
    except Exception:
        return None


def deny_text(finding):
    return (
        "idle-sleep-research-gate: REFUSED. Nothing in this command ran.\n"
        "This is an idle sleep of {seconds} s ({form}), and you have started no research since your last idle "
        "sleep ({idle} s idle so far; {limit} s is the most before research).\n"
        "Why a refusal and not a reminder: in one resident run three such sleeps (599, 600 and 549 s) took 55% "
        "of its active time while the research-topic skill never ran (g-374-16861, "
        "core/config/conventions/idle-sleep-research.md).\n"
        "Two cases are different. A wait on an external run while you HOLD a goal is registered with "
        "EXTERNAL_WAIT=1 (guard-1230). If the research tools themselves are failing, repeat the command with "
        "IDLE_RESEARCH_OK=<why> in front of it.\n"
        "Otherwise, while your run has time left, waiting is learning not done: invoke the research-topic skill "
        "now (step B4 of the all-blocked handler), working from your purpose in self.md or the booking's "
        "statement. Once it has started, this same sleep is allowed; the next idle sleep needs research again."
    ).format(
        seconds=finding["seconds"], form=_FORM_TEXT.get(finding.get("form"), "a sleep"),
        idle=finding["idle"], limit=finding["limit"])
