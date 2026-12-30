#!/usr/bin/env python3
"""commons_lane.py: the lessons a world may share with the commons, queued and screened.

WHAT IT DOES. Reads this world's reasoning bank, guardrails and settled pattern
signatures through their reader scripts and decides, for every active entry and in
this order: (1) may it leave the world at all (the world's own never-leave rules, then
a fail-closed default), (2) who
may read it once it has (a developer-tool lesson, or an agent-operations lesson that
stays members-only), (3) what a reader outside the world sees once internal ids, agent
names, file names, paths, hosts and framework words are replaced with plain words, and
(4) whether the result passes the local screen (commons_screen.py). What passes is
queued; everything else is REFUSED WITH A REASON. Nothing is dropped silently and
nothing is ever sent raw.

THIS STAGE SENDS NOTHING. It has no network code (a test reads the imports). The send
stage, commons_send.py (preview, then contribute, under the world's dial and the
gateway's tier), reads the ledger this one writes and adds its own rows to it. Journals
and experience rows are never candidates.

  <world>/commons-lane.yaml          per-world config; a real sweep requires it (empty is valid).
                                     `arm` creates it on an operator's say-so and never replaces one;
                                     `add-term` adds one private term to it and keeps the rest
  <world>/commons-lane-ledger.jsonl  append-only ledger (merge class a: line union)

A real sweep also requires a dial that permits egress (COMMONS_POLICY selective or public):
under private the lane is OFF and reads, queues and writes nothing. `queue --dry-run` has
neither requirement, so an operator can preview before deciding.

LEDGER ROWS (read with ledger_state(); a union merge keeps no line order, so the latest
row per key is chosen by `ts`, never by position):
  op=baseline  one per world, written by its first real sweep: the moment the lane started.
            An entry with no row is ADMITTED only when it was created at or after the cutoff
            (config `since`, else the earliest baseline), so loosening the dial shares what
            is learned from then on and never the history (world-contract Rule 3). The
            cutoff admits; it never withdraws a queued entry.
  op=entry  one per queued candidate: key, source, src_id, src_hash, rules_hash, audience,
            status (screened | refused | duplicate), reason, detail, content_hash,
            signature, notes. A candidate classified `domain` gets NO entry row: it is
            counted in the sweep row, so a world's whole backlog does not become rows.
  op=sweep  one per sweep: evaluated, unchanged, before_cutoff, new rows by status, refused
            by reason, not_shared by reason, cutoff, dry_run.
  The send stage adds status `contributed` entry rows (a screened entry reached the commons),
  `refused` rows with reason gateway_rejected | gateway_conflict, `duplicate` rows, and one
  op=send row per run that put anything on the wire (see commons_send.py).
A row is re-evaluated only when its source entry (src_hash) or the rules (rules_hash:
version, screen, effective config) changed, which makes a second sweep a no-op.

CONFIG (unknown keys are an ERROR, so a misspelt deny-list cannot become no deny-list):
  never_leave: {categories: [..], tags: [..]}   entries that never leave this world
  private_terms: [..]                           a hit REFUSES the entry
  redact: [..]                                  regexes replaced by "a private name": the
                                                world's host names and code names
  agent_names: [..]                             stripped, on top of the agents/ dir names
  since: DATE | DATETIME                        cutoff in place of the baseline: the operator's
                                                decision to share older lessons
  daily_cap: N                                  read by the send stage, not here
  tick: {agent, every_minutes, send}            read by commons-lane-tick.py, not here. agent: the
                                                one agent whose loop runs the sweep (absent = no
                                                tick); every_minutes: wall-clock gap between
                                                sweeps (default 60, 0 = every iteration); send:
                                                false (default) queues and reports what WOULD be
                                                sent, true sends. It is not part of rules_hash.

The WHY (sweep not hook, the signature shape, the fail-closed default):
core/config/rationale/commons-contribution-lane.md. Schema and CLI:
core/config/conventions/commons-contribution.md.
"""
from __future__ import annotations

import argparse
import bisect
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import commons_screen as screen  # noqa: E402

LEDGER_NAME = "commons-lane-ledger.jsonl"
CONFIG_NAME = "commons-lane.yaml"
# Raise this when a change makes the screen say something different for the same source and config, so that rows
# an older rule set screened are screened again. It stayed 1 through the reviews of 2026-11-13 because no world
# was to run the lane before they ended (the owner's ban: a world without commons-lane.yaml is dormant).
# It is 2 since the world's own id joined the screen (2026-11-14): the same lesson that named it was screened before.
# It is 3 since the contributor token went from sixteen letters to fourteen (2026-11-14): a world whose token was a
# finding of the secret scan had every lesson refused, and the same lesson is screened again.
# It is 4 since a developer-tool lesson stopped carrying its entry's own tags (2026-11-14): its tags are public and it is not
# members-only, and a row screened before holds a content hash made with tags the generalizer no longer makes.
# It is 5 since the generalizer began replacing what the first read of a real batch found still standing (2026-11-15): a
# setting's name, 7 to 11 hex characters, a path with a `<placeholder>` segment, an id with a letter suffix, and a few more
# kinds of source file. The send stage skips a row whose regenerated content hash differs, so the queue is screened again.
# It is 6 since the generalizer began replacing an address whose local part is a template (`name+<id>@domain`, `<user>@domain`), which the
# screen's email pattern cannot read, and since a lesson that still holds an `@` before a host after cleaning is refused (2026-11-17).
# It is 7 since a declared name of two or more words is met in any spelling even with marks in it, such as an apostrophe in either
# form or an emoji (2026-12-09): a lesson that spelled such a name another way was admitted, and is refused now.
# It is 8 since a private term is met inside Chinese, Japanese or Thai text, written with no spaces, and beside any non-ASCII
# letter: its edge is `_NAME_EDGE`, a Latin letter, a digit or an underscore, as for an agent name (2026-12-28, ).
RULES_VERSION = 8
SOURCES = ("reasoning-bank", "guardrail", "pattern-signature")
READERS = {"reasoning-bank": "reasoning-bank-read.sh", "guardrail": "guardrails-read.sh",
           "pattern-signature": "pattern-signatures-read.sh"}
READ_TIMEOUT = 300
# Defaults of the `tick:` block. No agent means no tick, and `send` stays false until the operator
# flips it, so arming the trigger is a stated decision and never a default (guard-314).
TICK_DEFAULTS = {"agent": None, "every_minutes": 60, "send": False}

# A signature is the one field the commons PUBLISHES, and the gateway scans every shape except
# an opaque one: a bare 16-hex hash or a slug of letters joined by - or _. So it is a prefix plus
# letters only: no title words, no digits, and never the public `zds:omni:` prefix.
SIGNATURE_PREFIX = {"agent-operations": "mind-ops-", "developer-tool": "mind-dev-"}
AUDIENCE_TAGS = {"agent-operations": ["agent-operations", "members-only"],
                 "developer-tool": ["developer-tool"]}
PROVENANCE = "mind-commons-lane/1 consent:generalized"

MAX_LESSON, MAX_CONTEXT, MAX_STEP, MAX_APPROACH_CHARS, MAX_STEPS = 240, 300, 600, 1800, 8
MAX_TAGS, MIN_LESSON = 16, 12
# An entry longer than this is refused, never cut: a redact pattern that matches along a run costs time in
# proportion to the square of the run (one unbroken run of 20,000 characters takes up to about two seconds for
# one pattern and a quarter of that at 10,000; ordinary text of that length takes about 15 milliseconds for
# four patterns), and cutting before cleaning could leave half of a private name at the cut. Of this box's
# 21,489 active entries 7 are longer (2026-11-13).
MAX_SOURCE_CHARS = 20_000

# A pattern signature is a lesson only once its outcomes have settled: enough recorded cases, and
# a prediction that held in most of them. A pattern nobody has measured, or that mostly failed,
# stays home. The evidence travels as WORDS in bands and never as a count: a count moves with every
# recorded outcome, and every change of the text is a new record in the commons (the content hash
# covers it). Shares are integer fractions (held/total >= num/den), so no float decides a band.
SIG_MIN_OUTCOMES = 5
SIG_SCALES = (50, 20, 10, 5)
SIG_BANDS = ((9, 10, "almost every time"), (3, 4, "most of the time"), (3, 5, "more often than not"))

# --------------------------------------------------------------------------- topic words --
# The developer-tool buckets of the shared topic taxonomy (the same word lists in every world,
# so the same topic lands in one bucket) and the agent-operations vocabulary. A label matches a
# keyword at a word boundary, with a suffix allowed for keywords of four letters or more.
# The shared taxonomy has a thirteenth bucket, `agent`; it is not here because its words are
# OPS_KEYWORDS, which classify a lesson as agent-operations before a topic is looked for.
# A developer-tool record's tags are these twelve words and its audience tag, and nothing else.
DEV_TOPICS = [
    ("database", ["database", "dynamodb", "dynamo", "nosql", "sql", "postgres", "mysql", "sqlite", "datastore", "partition", "key-schema", "table"]),
    ("auth", ["auth", "oauth", "cognito", "login", "signin", "jwt", "token", "credential", "rbac", "permission", "identity"]),
    ("deployment", ["deploy", "release", "rollout", "rollback", "lambda", "amplify", "docker", "terraform", "provision", "cutover"]),
    ("ci", ["ci", "cd", "pipeline", "workflow", "github-action", "gradle", "build-system"]),
    ("testing", ["test", "pytest", "vitest", "jest", "mock", "fixture", "coverage", "flaky", "regression", "assertion"]),
    ("frontend", ["frontend", "react", "nextjs", "css", "tailwind", "component", "render", "dom", "browser"]),
    ("api", ["api", "endpoint", "rest", "graphql", "http", "webhook", "route", "request", "response", "handler"]),
    ("data", ["data", "parse", "json", "csv", "etl", "ingest", "serialize", "deserialize", "transform", "jsonl"]),
    ("debugging", ["debug", "bug", "error", "exception", "traceback", "crash", "root-cause", "diagnose", "stacktrace"]),
    ("config", ["config", "env", "environment", "setting", "path-resolution", "yaml", "toml", "dotenv"]),
    ("security", ["security", "secret", "scan", "leak", "redact", "privacy", "encrypt", "vulnerability", "sanitize", "scrub"]),
    ("perf", ["performance", "latency", "optimize", "cache", "throughput", "bottleneck", "concurrency"]),
]
OPS_KEYWORDS = [
    "agent", "reasoning", "memory", "knowledge", "aspiration", "reflection", "hypothesis", "guardrail",
    "curriculum", "verification", "verify", "evidence", "retrieval", "learning", "loop", "autonomy",
    "autonomous", "coordination", "workflow", "prompt", "context", "planning", "delegation", "subagent",
    "framework", "methodology", "gate", "hook", "skill", "worker", "reducer", "handoff", "session",
    "compaction", "autocompact",
]


_SUFFIXES = r"(?:s|es|ed|ing|er|ers|ment|ments)?"


def _compile_keywords(words):
    # A keyword, its plural and its common verb or noun forms, at word boundaries: `rest` must
    # not match `restraint`, which an open `[a-z]*` suffix would let it do.
    return [re.compile(rf"\b{re.escape(kw)}{_SUFFIXES}\b", re.ASCII) for kw in words]


_DEV = [(bucket, _compile_keywords(words)) for bucket, words in DEV_TOPICS]
_OPS = _compile_keywords(OPS_KEYWORDS)


def topic_buckets(strings) -> list:
    """Sorted developer-tool buckets any of `strings` matches."""
    hay = [s.lower() for s in strings if isinstance(s, str)]
    return sorted(b for b, res in _DEV if any(r.search(s) for r in res for s in hay))


def ops_match(strings) -> bool:
    hay = [s.lower() for s in strings if isinstance(s, str)]
    return any(r.search(s) for r in _OPS for s in hay)


# ------------------------------------------------------------------------------ config --
class ConfigError(Exception):
    """The world's config cannot be read. Fail closed: no config is not the same as bad config."""


def _str_list(value, what):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ConfigError(f"{CONFIG_NAME}: {what} must be a list of strings")
    return [x.strip() for x in value if x.strip()]


def _nfkc_list(value, what):
    """`_str_list`, each entry in the Unicode form `clean_text` puts the text in (NFKC). A private
    term or agent name typed decomposed or full-width would otherwise be compared against text that
    is no longer in that form, and never fire. (A redact pattern is a regex and is refused instead:
    see `_redact_patterns`.)"""
    out = [unicodedata.normalize("NFKC", x).strip() for x in _str_list(value, what)]
    return [x for x in out if x]


def _redact_patterns(value) -> list:
    """The `redact` list, each pattern checked to be usable, so a bad one fails when it is written and
    not at the first sweep. A pattern is used exactly as typed or refused, never rewritten. Refused: a
    pattern that is not a regex; one NFKC would rewrite (the text is in that form before a pattern runs
    on it, and a rewritten pattern can mean something else: a full-width parenthesis becomes a group, a
    full-width letter after a backslash an escape, one after `(?` a flag, and an accent typed as two
    characters is composed, which can move the end of a character class's range); one that matches the
    empty string (it would match everywhere). Each pattern is compiled and applied on its own, so groups,
    back-references and a leading `(?i)` all mean what they say."""
    out = []
    for pattern in _str_list(value, "redact"):
        plain = unicodedata.normalize("NFKC", pattern)
        if plain != pattern:
            raise ConfigError(f"{CONFIG_NAME}: redact pattern {pattern!r} has characters NFKC rewrites (full-width forms, "
                              f"ligatures, non-breaking spaces, an accent typed as two characters and the like; it would "
                              f"read {plain!r}). The text is in that form before a pattern runs on it, and a rewritten "
                              f"pattern can mean something else, so type it in that form yourself")
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"{CONFIG_NAME}: redact pattern {pattern!r} is not a regex ({exc})") from exc
        if compiled.fullmatch(""):
            raise ConfigError(f"{CONFIG_NAME}: redact pattern {pattern!r} matches the empty string, which is every "
                              f"position in the text; require at least one character")
        out.append(pattern)
    return out


def _tick_config(value) -> dict:
    """The `tick:` block, validated. A misspelt key or a wrong type is an error and never a
    default: `send: "false"` read as true would arm the sender."""
    if value is None:
        return dict(TICK_DEFAULTS)
    if not isinstance(value, dict) or set(value) - set(TICK_DEFAULTS):
        raise ConfigError(f"{CONFIG_NAME}: tick takes only {', '.join(TICK_DEFAULTS)}")
    out = dict(TICK_DEFAULTS)
    agent = value.get("agent")
    if agent is not None:
        if not isinstance(agent, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,40}", agent.strip()):
            raise ConfigError(f"{CONFIG_NAME}: tick.agent must be an agent name")
        out["agent"] = agent.strip().lower()
    every = value.get("every_minutes", out["every_minutes"])
    if not isinstance(every, int) or isinstance(every, bool) or every < 0:
        raise ConfigError(f"{CONFIG_NAME}: tick.every_minutes must be a whole number, 0 or more")
    out["every_minutes"] = every
    send = value.get("send", out["send"])
    if not isinstance(send, bool):
        raise ConfigError(f"{CONFIG_NAME}: tick.send must be true or false")
    out["send"] = send
    return out


def _default_config() -> dict:
    return {"never_leave": {"categories": [], "tags": []}, "private_terms": [], "redact": [],
            "agent_names": [], "since": None, "daily_cap": 20, "tick": dict(TICK_DEFAULTS), "present": False}


def load_config(world_dir) -> dict:
    """The world's config with defaults filled in. `present` says whether the file exists: a real
    sweep requires it (an operator states what never leaves, even if the lists are empty)."""
    if not world_dir:
        raise ConfigError("no world directory resolved (set WORLD_PATH or pass world_dir)")
    path = Path(world_dir) / CONFIG_NAME
    if not path.is_file():
        return _default_config()
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigError(f"{CONFIG_NAME}: unreadable ({type(exc).__name__}: {exc})") from exc
    return parse_config(data)


def parse_config(data) -> dict:
    """The config for YAML that is already loaded (None is an empty file), validated and with defaults
    filled in. load_config reads the file through it, and `arm` checks the text it is about to write
    through it, so a file `arm` writes is one the loader accepts."""
    cfg = _default_config()
    cfg["present"] = True
    if data is None:
        return cfg
    if not isinstance(data, dict):
        raise ConfigError(f"{CONFIG_NAME}: top level must be a mapping")
    unknown = sorted(set(data) - {"never_leave", "private_terms", "redact", "agent_names", "since", "daily_cap", "tick"})
    if unknown:
        raise ConfigError(f"{CONFIG_NAME}: unknown key(s) {unknown}")
    nl = data.get("never_leave") or {}
    if not isinstance(nl, dict) or set(nl) - {"categories", "tags"}:
        raise ConfigError(f"{CONFIG_NAME}: never_leave takes only categories and tags")
    cfg["never_leave"] = {"categories": [x.lower() for x in _str_list(nl.get("categories"), "never_leave.categories")],
                          "tags": [x.lower() for x in _str_list(nl.get("tags"), "never_leave.tags")]}
    cfg["private_terms"] = _nfkc_list(data.get("private_terms"), "private_terms")
    cfg["redact"] = _redact_patterns(data.get("redact"))
    cfg["agent_names"] = _nfkc_list(data.get("agent_names"), "agent_names")      # matched without regard to case, so kept as written
    since = data.get("since")
    if since is not None:
        cfg["since"] = _normalize_since(since)
    cap = data.get("daily_cap", cfg["daily_cap"])
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
        raise ConfigError(f"{CONFIG_NAME}: daily_cap must be a whole number, 0 or more")
    cfg["daily_cap"] = cap
    cfg["tick"] = _tick_config(data.get("tick"))
    return cfg


def _normalize_since(value) -> str:
    """A date or datetime as YYYY-MM-DDTHH:MM:SS (naive UTC), or ConfigError."""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value).strip()
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}:\d{2}))?(?:\.\d+)?Z?", text)
    if not m:
        raise ConfigError(f"{CONFIG_NAME}: since must be a date or a YYYY-MM-DDTHH:MM:SS time, got {value!r}")
    return f"{m.group(1)}T{m.group(2) or '00:00:00'}"


def _agent_names_from_disk() -> list:
    """Names of the agents on this box: an agents/ directory that has a self.md. Leftover and
    shared directories are not agents, and a name like `shared` would eat ordinary prose."""
    try:
        import _paths
        root = Path(_paths.agents_root())
        return sorted(p.name for p in root.iterdir()
                      if p.is_dir() and (p / "self.md").is_file() and re.fullmatch(r"[a-z][a-z0-9-]{2,30}", p.name))
    except Exception:
        return []


def effective_config(world_dir, extra_agent_names=None) -> dict:
    """The world's config plus the agents' names found in this checkout. Nothing box-local joins
    it: the result feeds rules_hash, and two boxes sharing one ledger would otherwise re-evaluate
    each other's rows on every sweep. A host name is the world's to declare under `redact`."""
    cfg = load_config(world_dir)
    names = set(cfg["agent_names"]) | set(_agent_names_from_disk()) | {n.lower() for n in (extra_agent_names or [])}
    cfg["agent_names"] = sorted(n for n in names if len(n) >= 3)
    return cfg


def rules_hash(cfg) -> str:
    """Changes when anything that decides a verdict changes (rules version, screen, config)."""
    payload = {"v": RULES_VERSION, "screen": screen.SCREEN_SOURCE, "complete": screen.SCREEN_COMPLETE,
               "never_leave": cfg["never_leave"], "private_terms": sorted(cfg["private_terms"]),
               "agent_names": sorted(cfg["agent_names"]), "redact": sorted(cfg["redact"])}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


# ------------------------------------------------------------------------------- arming --
# Rationale (WHY arming is one narrow verb): core/config/rationale/commons-lane-tick.md
class ArmRefused(Exception):
    """`arm` or `add-term` declined, and says why. Nothing was written."""


def _exists_message(target) -> str:
    return f"{target.name} already exists in this world, and arm never replaces a config: edit it by hand, or move it aside first"


def _create_only(target, data) -> None:
    """Write `data` as `target`, only if no file is there once the lock is held. It rides _fileops,
    which is what carries a write to the shared store on an own-cloud box (a bare open() would not:
    guard-1052) and what serializes this with a peer that arms the same world."""
    from _fileops import locked_modify_yaml

    def only_if_absent(_current):
        if target.exists():     # inside the lock and after the backend's refresh: a peer's file is visible here
            raise ArmRefused(_exists_message(target))
        return data

    locked_modify_yaml(target, only_if_absent)


def arm(world_dir, *, agent, every_minutes=TICK_DEFAULTS["every_minutes"], categories=(), tags=(), private_terms=(),
        redact=(), nothing_private=False, write=False) -> dict:
    """Create this world's CONFIG_NAME on an operator's say-so; returns {path, text, config, written}.

    Dry unless `write`: it composes and checks the file and writes nothing. It never replaces a file
    that exists, and it never turns sending on: `tick.send` is written false and flipping it stays a
    hand edit after the tick log has been read. `since`, `daily_cap` and `agent_names` stay at their
    defaults.

    The caller must STATE what never leaves: at least one of the four lists, or `nothing_private`.
    Empty lists are a valid config, but a helper that wrote them by default would turn "stated, not
    assumed" into a formality. The text is composed, parsed and checked BEFORE the write, never after
    (guard-3150), and the file is read back from disk after it: the writer's exit code is not evidence
    that the file landed (rb-12668)."""
    if not world_dir or not Path(world_dir).is_dir():       # a typo'd path must not become a new directory
        raise ArmRefused(f"no world directory to write into ({world_dir or 'unresolved'}): set WORLD_PATH to an existing world")
    raw = {"never_leave": {"categories": list(categories), "tags": list(tags)}, "private_terms": list(private_terms),
           "redact": list(redact), "tick": {"agent": agent, "every_minutes": every_minutes, "send": False}}
    try:
        cfg = parse_config(raw)
    except ConfigError as exc:
        raise ArmRefused(str(exc)) from exc
    declared = bool(cfg["never_leave"]["categories"] or cfg["never_leave"]["tags"] or cfg["private_terms"] or cfg["redact"])
    if declared and nothing_private:
        raise ArmRefused("--nothing-private says no list is needed, so it cannot be combined with one")
    if not declared and not nothing_private:
        raise ArmRefused("state what never leaves this world: pass --never-leave-category, --never-leave-tag, "
                         "--private-term or --redact (each can repeat), or --nothing-private if there is nothing to "
                         "declare. Empty lists are valid, but they have to be a decision and not a default")
    name, known = cfg["tick"]["agent"], _agent_names_from_disk()
    if name not in known:
        raise ArmRefused(f"no agent named {name} (one with a self.md) in this checkout; found: {', '.join(known) or 'none'}")
    import yaml
    data = {"never_leave": cfg["never_leave"], "private_terms": cfg["private_terms"], "redact": cfg["redact"],
            "tick": cfg["tick"]}
    text = yaml.dump(data, Dumper=yaml.CSafeDumper, default_flow_style=False, allow_unicode=True, sort_keys=False)
    if parse_config(yaml.safe_load(text)) != cfg:
        raise RuntimeError("the composed file does not read back as the config it was composed from; nothing was written")
    target = Path(world_dir) / CONFIG_NAME
    if target.exists():
        raise ArmRefused(_exists_message(target))
    if write:
        _create_only(target, data)
        if load_config(world_dir) != cfg:
            raise RuntimeError(f"{CONFIG_NAME} was written, but what is on disk is not what was composed; "
                               f"read {target} before relying on it")
    return {"path": str(target), "text": text, "config": cfg, "written": bool(write)}


# ------------------------------------------------------------------------------ add-term --
# Rationale (WHY a second narrow verb, and why it only adds): core/config/rationale/commons-lane-tick.md
def _with_term(current, term):
    """`(data, config)`: `current`, the parsed YAML of an existing config, with `term` appended to its private terms, and the
    config that data must read back as; `(None, config)` when the config already holds `term`, which then stays as it is.
    Nothing here touches a file, and every earlier term is kept as it was written. A term is compared in the form the loader
    reads it in (NFKC), so one typed decomposed or full-width is the same term. A difference of case is NOT the same term: the
    screen reads case its own way, and an exact test can only add a redundant term, never skip a name the screen would miss."""
    try:
        old = parse_config(current)
    except ConfigError as exc:      # its text can hold the world's own patterns: say that it refuses and where to read why
        raise ArmRefused(f"the existing {CONFIG_NAME} is not one the loader accepts, and add-term does not rewrite a config it "
                         f"refuses: `commons-lane.sh status` prints why, and it is fixed by hand") from exc
    if term in old["private_terms"]:
        return None, old
    data = dict(current or {})
    data["private_terms"] = [*(data.get("private_terms") or []), term]
    want = {**old, "private_terms": [*old["private_terms"], term]}
    if parse_config(data) != want:
        raise RuntimeError("the composed config does not read back as the config it was composed from; nothing was written")
    return data, want


def add_private_term(world_dir, term, *, write=False) -> dict:
    """Add one private term to this world's EXISTING CONFIG_NAME; returns {path, config, added, written}.

    Dry unless `write`. Every earlier term and every other key stays as it is: `tick.send` is left as the operator set it (`arm`
    writes it false, and this verb never touches it), so a world already sending keeps sending. A term the config already holds is
    not added twice: nothing is locked or written, so a caller may repeat the call on every boot and the file is written once.
    A world with no config is refused (`arm` creates one, on an operator's say-so), and so is a config the loader refuses: a rewrite
    would carry the fault along. The file is re-serialized from its parsed content, so a comment in it is not kept.

    The change is composed and checked BEFORE the lock (guard-3150), composed again INSIDE it (a peer may have written in between),
    written through _fileops.locked_modify_yaml, and the file is read back after it: the writer's exit is not evidence that the file
    landed (rb-12668). Nothing it prints or raises carries the term."""
    if not world_dir or not Path(world_dir).is_dir():       # a typo'd path must not become a new directory
        raise ArmRefused(f"no world directory to write into ({world_dir or 'unresolved'}): set WORLD_PATH to an existing world")
    term = unicodedata.normalize("NFKC", term).strip() if isinstance(term, str) else ""
    if not term:
        raise ArmRefused("a private term has to be a string with something in it")
    try:
        term.encode("utf-8")
    except UnicodeEncodeError:      # a byte on the command line that is not UTF-8 reads as a lone surrogate, and the lock's own check quotes it
        raise ArmRefused("a private term has to be text that can be written as UTF-8, and this one holds a character that cannot") from None
    target = Path(world_dir) / CONFIG_NAME
    missing = f"no {CONFIG_NAME} in this world to add to: `arm` creates one, on an operator's say-so"
    if not target.is_file():
        raise ArmRefused(missing)
    import yaml
    try:
        current = yaml.safe_load(target.read_text(encoding="utf-8"))
    except Exception as exc:        # a YAML error prints the line it stopped at, which can be a term: the type is enough
        raise ArmRefused(f"{CONFIG_NAME} is unreadable ({type(exc).__name__}), and add-term does not rewrite what it cannot read: "
                         f"`commons-lane.sh status` prints why") from exc
    data, want = _with_term(current, term)
    if data is None or not write:
        return {"path": str(target), "config": want, "added": data is not None, "written": False}
    from _fileops import locked_modify_yaml
    seen = {}

    def add_inside_the_lock(now):
        if not target.exists():     # inside the lock and after the backend's refresh, as `arm` looks
            raise ArmRefused(missing)
        fresh, expected = _with_term(now, term)
        seen.update(added=fresh is not None, want=expected)
        return now if fresh is None else fresh

    locked_modify_yaml(target, add_inside_the_lock, skip_if_unchanged=True)
    want = seen.get("want", want)
    if load_config(world_dir) != want:
        raise RuntimeError(f"{CONFIG_NAME} was written, but what is on disk is not what was composed; "
                           f"read {target} before relying on it")
    added = seen.get("added", True)
    return {"path": str(target), "config": want, "added": added, "written": added}


# -------------------------------------------------------------------------- candidates --
def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _str_items(value) -> list:
    if isinstance(value, str):
        value = [value]
    return [x.strip() for x in value if isinstance(x, str) and x.strip()] if isinstance(value, list) else []


def _first_sentence(text: str) -> str:
    m = re.search(r"(?<=[.!?])\s", text)
    return text[:m.start()].strip() if m else text.strip()


def _count(value):
    """A recorded count, or None. A bool is an int in Python and is not a count."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def signature_evidence(entry) -> str:
    """The one sentence of evidence a pattern signature carries once its outcomes have settled,
    or "" while they have not. Worked from the raw counters, never from the stored `accuracy`,
    which can lag them."""
    stats = entry.get("outcome_stats")
    if not isinstance(stats, dict):
        return ""
    total, held = _count(stats.get("total")), _count(stats.get("confirmed"))
    if total is None or held is None or held > total or total < SIG_MIN_OUTCOMES:
        return ""
    word = next((w for num, den, w in SIG_BANDS if held * den >= total * num), None)
    if word is None:
        return ""
    scale = next((n for n in SIG_SCALES if total >= n), SIG_MIN_OUTCOMES)
    return f"Recorded outcomes ({scale} or more cases): this pattern held {word}."


def make_candidate(source: str, entry):
    """A normalized candidate from one reasoning-bank, guardrail or pattern-signature record,
    or None when the record is not active, has no usable text, or (a signature) has not settled."""
    if not isinstance(entry, dict) or (_text(entry.get("status")) or "active") != "active":
        return None
    ident = _text(entry.get("id"))
    if not ident:
        return None
    if source == "reasoning-bank":
        lesson, body = _text(entry.get("title")), _text(entry.get("content")) or _text(entry.get("description"))
        if not lesson or not body:
            return None
        when = entry.get("when_to_use")
        conditions = _str_items(when.get("conditions") if isinstance(when, dict) else when)
        etype = _text(entry.get("type"))
        cand = {"lesson": lesson, "body": body, "conditions": conditions,
                "applies_to": _text(entry.get("applies_to")), "etype": etype, "origin": "",
                "outcome": {"success": "success", "failure": "failure"}.get(etype, "unknown")}
    elif source == "guardrail":
        rule = _text(entry.get("rule"))
        if not rule:
            return None
        lesson = _text(entry.get("title")) or _first_sentence(rule)
        body = rule if _text(entry.get("title")) else (rule[len(lesson):].strip() or rule)
        hint = _text(entry.get("action_hint"))
        if hint:
            body = f"{body}\n\n{hint}"
        cand = {"lesson": lesson, "body": body, "conditions": _str_items(entry.get("trigger_condition")),
                "applies_to": "", "etype": "rule", "origin": _text(entry.get("source")), "outcome": "rule"}
    elif source == "pattern-signature":
        name, expected, evidence = _text(entry.get("name")), _text(entry.get("expected_outcome")), signature_evidence(entry)
        if not name or not expected or not evidence:
            return None
        # The evidence goes FIRST, as one short step: generalize() ends the approach at the first
        # step it has to cut, and the evidence must never be what that cut removes. What to expect
        # follows as ONE paragraph, so the description keeps its room. A slug name is read as words.
        body = "\n\n".join(p for p in (evidence, " ".join(expected.split()), _text(entry.get("description"))) if p)
        cand = {"lesson": name if " " in name else re.sub(r"[-_]+", " ", name), "body": body,
                "conditions": _str_items(entry.get("conditions")), "applies_to": "", "etype": "pattern",
                "origin": _text(entry.get("source")), "outcome": "unknown"}
    else:
        return None
    cand.update({"source": source, "src_id": ident, "key": f"{source}:{ident}",
                 "category": _text(entry.get("category")), "tags": _str_items(entry.get("tags")),
                 "created": _text(entry.get("created"))})
    cand["src_hash"] = hashlib.sha256(json.dumps(
        {k: cand[k] for k in ("lesson", "body", "conditions", "category", "tags", "applies_to", "etype", "origin")},
        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return cand


# ----------------------------------------------------------------------- classification --
_USER_ORIGIN = re.compile(r"\b(user|owner|operator|directive|customer|client|stakeholder)\b", re.I)


def _label_set(*values) -> set:
    out = set()
    for v in values:
        v = v.lower()
        if v:
            out.add(v)
            out.update(t for t in re.split(r"[^a-z0-9]+", v) if t)
    return out


def classify(cand: dict, cfg: dict) -> tuple:
    """(audience, reason). audience is agent-operations, developer-tool or domain; domain never
    leaves the world. The default is domain: an entry must EARN a shareable audience."""
    nl = cfg["never_leave"]
    if _label_set(cand["category"]) & set(nl["categories"]):
        return "domain", "never_leave_category"
    if _label_set(*cand["tags"]) & set(nl["tags"]):
        return "domain", "never_leave_tag"
    if cand["etype"] == "user_provided":
        return "domain", "user_provided"
    if cand["origin"] and _USER_ORIGIN.search(cand["origin"]):
        return "domain", "user_origin"
    labels = [cand["category"]] + cand["tags"]
    if cand["applies_to"] in ("any", "framework") or ops_match(labels):
        return "agent-operations", "operations"
    if topic_buckets(labels):
        return "developer-tool", "developer_topic"
    return "domain", "unclassified_domain"


# ----------------------------------------------------------------------- generalization --
class Refused(Exception):
    def __init__(self, reason: str, detail=None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


_F = re.ASCII | re.IGNORECASE
_ID_WORDS = {"rb": "an earlier lesson", "guard": "a rule", "g": "a task", "asp": "a project",
             "pt": "a prep task", "bel": "a belief", "trans": "a transition", "sq": "a question",
             "sig": "a pattern", "sa": "a strategy", "exp": "an experience",
             "grant": "a standing permission", "gap": "a skill gap", "msg": "a message"}
_ID_RE = re.compile(
    r"(?<![\w.@-])(?:(?P<p>rb|guard|g|asp|pt|bel|trans|sq|sig|sa|grant|gap)-[a-z]?\d+(?:-\d+)*(?:-[a-z])?"     # `g-12-3-d`: a goal's part
    r"|(?P<m>msg)-\d{8}-\d{6}(?:-[a-z]+-\d+)?|(?P<e>exp)-[a-z0-9][a-z0-9-]*)(?![\w-])", _F)
_PIPELINE_ID = re.compile(r"(?<![\w-])\d{4}-\d{2}-\d{2}_[\w-]+", re.ASCII)
_URL = re.compile(r"https?://[^\s\"'<>)\]]+", _F)
_TLDS = ("com|net|org|edu|gov|mil|biz|io|ai|co|dev|app|cloud|us|uk|eu|de|fr|nl|ca|au|jp|cn|local|"
         "localdomain|internal|intranet|lan|corp|arpa")
_HOST = re.compile(r"(?<![\w@.-])(?:[A-Za-z0-9_-]{1,63}\.)+(?:" + _TLDS + r")(?![\w-]|\.[A-Za-z0-9])", _F)
# An address whose local part is a template (`name+<id>@domain`, `<user>@domain`, `{user}@domain`, `[user]@domain`). The screen's email
# pattern needs a name character right before the `@`, so it reads none of these, and the host rule above skips a host that follows an `@`:
# the domain reached a reader as written (found in the first read of a real batch, 2026-11-17). A name is required before the `@`, so
# `@decorator.attr` is not read as an address. A match starts at the first character of its run and never inside one, and each template
# segment is bounded, so the time stays linear in the text (the screen's own email pattern has the same start guard).
_AT_LOCAL = r"(?:[\w.%+-]|<[\w.%+-]{1,40}>|\{[\w.%+-]{1,40}\}|\[[\w.%+-]{1,40}\])"
_EMAIL_TEMPLATE = re.compile(r"(?<![\w.%+<>{}\[\]-])" + _AT_LOCAL + r"+@(?:[A-Za-z0-9_-]{1,63}\.)+[A-Za-z]{2,24}(?![\w-]|\.[A-Za-z0-9])", re.ASCII)
# What cleaning leaves as an `@` before a host (a bare `@domain`, or a form the pattern above does not read) refuses the lesson: an address
# the lane could not replace must not leave. The suffixes are the host rule's own, so `@pytest.mark.parametrize` and `@types/node` stay.
_AT_DOMAIN = re.compile(r"@(?:[A-Za-z0-9_-]{1,63}\.)+(?:" + _TLDS + r")(?![\w-]|\.[A-Za-z0-9])", _F)
_WINPATH = re.compile(r"\b[A-Za-z]:\\[^\s\"'<>)\]]*", re.ASCII)
# A path written as a template names the same layout a path does (`agents/<agent>/sessions/<id>/`), so a `<placeholder>` counts
# as a segment character in the four path patterns. Text without one is read exactly as it was. A path does not begin right after
# a `>` either: that one may close a placeholder, and a match started inside a run of them (`<a><b><c>`) would read the rest of
# the run again for each, in time proportional to the square of the run.
_SEG = r"(?:[\w.@+-]|<[\w.@+-]{1,40}>)+"
_SEG_NODOT = r"(?:[\w@+-]|<[\w.@+-]{1,40}>)+"
_PATH_START = r"(?<![\w@./+>-])"
_PATH_BARE = re.compile(_PATH_START + _SEG + r"(?:/" + _SEG + r"){2,}/?", _F)
_PATH_LED = re.compile(r"(?:~|\.{1,2})?(?:/" + _SEG + r"){2,}/?", _F)
_PATH_ROOT = re.compile(
    r"(?<![\w@./+-])(?:core|world|meta|agents|mind_api|src|lib|bin|etc|usr|var|opt|tmp|home|app|apps|"
    r"node_modules|\.claude|\.github)/" + _SEG, _F)
_PATH_EXT = re.compile(_PATH_START + _SEG_NODOT + r"/" + _SEG_NODOT + r"\.[A-Za-z]{1,5}\b", _F)
_FILE = re.compile(r"(?<![\w@/.+-])[\w+-]+(?:\.[\w+-]+)*\.(?:sh|py|jsonl|yaml|yml|json|md|toml|cfg|conf|log|lock|bak|"
                   r"txt|out|ts|tsx|cjs|mjs)\b(?![\w@/-])", _F)
_PUBLIC_FILES = {"readme.md", "package.json", "package-lock.json", "tsconfig.json", "pyproject.toml",
                 "docker-compose.yml", "docker-compose.yaml", "cargo.toml", "setup.py", "conftest.py",
                 "composer.json", "manifest.json"}
_HEX = re.compile(r"\b[0-9a-fA-F]{12,}\b", re.ASCII)
# A short id: the eight characters of a session's, the seven to ten of a commit's. It needs a digit and a letter of a to f, so a
# number (`20261115`) and a word made of those letters (`effaced`) stay.
_HEX_SHORT = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,11}\b", _F)
# A setting's name: capitals and digits joined by underscores (`SOME_SETTING`). The world chose it, whether it is read from the
# environment or from a file, so it goes, even after a minus sign (`lines[-SOME_NAME:]`). After a dot it is read off a module
# (`lane.SOME_NAME`) and stays, like the other code names the lane does not replace. So do the codes and refs that belong to the
# operating system, a protocol or git and never to a world: `E_`, `ERR_`, `ERROR_`, `STATUS_`, `O_`, `AF_` and `SIG_` names
# (`E_ACCESSDENIED`, `O_APPEND`) and the refs `ORIG_HEAD`, `FETCH_HEAD`, `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REBASE_HEAD`.
_SETTING = re.compile(
    r"(?<![\w.@/])(?!(?:E|ERR|ERROR|STATUS|O|AF|SIG)_|(?:ORIG|FETCH|MERGE|CHERRY_PICK|REBASE)_HEAD(?![\w-]))"
    r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![\w-])", re.ASCII)
_SLASH_COMMAND = re.compile(r"(?<![\w/.:@~-])/[a-z][a-z0-9-]{2,}(?![\w/.@-])", re.ASCII)
_PLAIN_WORDS = [(re.compile(p, f), w) for p, f, w in (
    (r"\bguardrails\b", _F, "rules"), (r"\bguardrail\b", _F, "rule"),
    (r"\breasoning[- ]bank\b", _F, "lesson notes"), (r"\bknowledge[- ]tree\b", _F, "notes"),
    (r"\baspirations\b", _F, "projects"), (r"\baspiration\b", _F, "project"),
    (r"\bworker[- ]bod(?:y|ies)\b", _F, "worker"), (r"\breducer\b", _F, "coordinator"),
    (r"\bMinds\b", re.ASCII, "agents"), (r"\bMind\b", re.ASCII, "agent"))]
_SECRETS = [re.compile(p, re.ASCII) for p in (
    r"\bAKIA[0-9A-Z]{16}\b", r"\bgh[pousr]_[A-Za-z0-9]{30,}", r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S{8,}")]
_LEADING_UNDERSCORE = re.compile(r"(?<!\w)_(?=[A-Za-z])")
_EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]")
_COMPOUND_JOINT = re.compile(r"[/+=]")
_WORDLIKE = re.compile(r"[A-Za-z]+\d*|\d+")
# What the replacements above write, without their article: the backticks around one are dropped
# and a determiner before one loses its own article ("the a path" -> "the path").
_PHRASES = ("script|data file|document|path|host|link|address|network address|identifier|hash|setting|command|"
            "private name|earlier lesson|rule|task|project|prep task|belief|transition|question|pattern|"
            "strategy|experience|standing permission|skill gap|message|agent|hypothesis|amount")
_DETERMINER_ARTICLE = re.compile(r"\b(the|this|that|these|those|its|their|our|your|my) an? (?=(?:" + _PHRASES + r")\b)", _F)
_DOUBLE_ARTICLE = re.compile(r"\b(?:a|an) (an? )", _F)
_AN_BEFORE_VOWEL = re.compile(r"\b([Aa]) (?=(?:agent|address|identifier|experience|earlier)\b)")


_NAME_EDGE = r"(?-i:[A-Za-z0-9_])"


def _edge_before(term: str) -> str:
    """The look-behind for a private term: none when the term starts with a non-ASCII letter (it is met inside a run of
    Chinese or Thai, written with no spaces), else the name edge: a longer word that only ends like the term is not it."""
    return "" if term[:1].isalnum() and not term[:1].isascii() else rf"(?<!{_NAME_EDGE})"


def _edge_after(term: str) -> str:
    return "" if term[-1:].isalnum() and not term[-1:].isascii() else rf"(?!{_NAME_EDGE})"


def _agent_regex(names):
    # The edges are ASCII word characters on purpose: a name next to a non-ASCII letter is still that
    # name. They are switched back to case-sensitive (`_NAME_EDGE`): under IGNORECASE the class [A-Za-z]
    # also takes the dotless and the dotted I, and `alphaı` would read as a longer word. The name itself
    # folds case by Unicode rules, so `Zoë` finds `ZOË`; its full case fold is listed beside it, so
    # `Strauß` finds `STRAUSS`.
    names = sorted({v for n in names if n for v in (n, n.casefold())}, key=len, reverse=True)
    return re.compile(rf"(?<!{_NAME_EDGE})(?:" + "|".join(re.escape(n) for n in names) + rf")(?!{_NAME_EDGE})",
                      re.IGNORECASE) if names else None


def _id_word(m):
    return _ID_WORDS[(m.group("p") or m.group("m") or m.group("e")).lower()]


def _file_word(m):
    name = m.group(0)
    if name.lower() in _PUBLIC_FILES:
        return name
    ext = name.rsplit(".", 1)[1].lower()
    return {"sh": "a script", "py": "a script", "ts": "a script", "tsx": "a script", "cjs": "a script", "mjs": "a script",
            "md": "a document"}.get(ext, "a data file")


def _with_case(repl):
    def sub(m):
        return repl[:1].upper() + repl[1:] if m.group(0)[:1].isupper() else repl
    return sub


class _Redactions:
    """The world's redact patterns, applied as a set. Each pattern is compiled on its own and
    finds its match at EVERY start position; the spans of all of them are merged and each merged
    span is replaced once. What is replaced depends on neither the order the patterns are listed in
    nor how long their text is. Joined into one alternation, `build` listed ahead of `buildhost`
    left `host` behind, and sorted by pattern length `acme-prod-eu` lost to `acme(?:-prod)?` and
    left `-eu` behind. It quacks like the compiled regex it replaces: `search` and `subn`."""

    def __init__(self, patterns):
        self._compiled = [re.compile(p, re.IGNORECASE) for p in patterns]

    def _spans(self, text):
        for rx in self._compiled:
            pos = 0
            while pos <= len(text):          # search() clamps a start past the end, so the bound is the loop's own
                m = rx.search(text, pos)
                if m is None:
                    break
                if m.end() > m.start():      # a zero-width match (a lookahead) names no text
                    yield m.start(), m.end()
                pos = m.start() + 1          # the next start, so overlapping matches of one pattern are all found

    def search(self, text):
        return next(self._spans(text), None) is not None

    def subn(self, repl, text):
        merged = []
        for start, end in sorted(self._spans(text)):
            if merged and start <= merged[-1][1]:        # overlapping or touching spans are one name
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        out, last = [], 0
        for start, end in merged:
            out += [text[last:start], repl]
            last = end
        out.append(text[last:])
        return "".join(out), len(merged)


def _redactions(patterns):
    return _Redactions(patterns) if patterns else None


def clean_text(text: str, agent_re=None, redactions=None, names=()) -> tuple:
    """`text` with everything internal replaced by plain words, and the kinds that fired.
    `redactions` is the world's own redaction patterns (host names, code names), a `_redactions` set. `names` is a list of
    regexes for the names the caller refuses in any spelling (the world's own id, a private term of two or more words): a
    setting's name that holds one is left standing, so that the caller's refusal still meets it."""
    # Empty brackets go first: `f()/g()` becomes the token `f/g`, and that join must exist before
    # any detector looks, not appear after the one that would have caught it.
    text = _EMPTY_BRACKETS.sub("", unicodedata.normalize("NFKC", text))
    fired = []

    def apply(kind, rx, repl):
        nonlocal text
        text, n = rx.subn(repl, text)
        if n:
            fired.append(kind)

    def apply_outside_flagged(kind, rx, repl, keep=()):
        # A rule that replaces only PART of a token (a short hash, a setting's name) leaves whole a token the screen would refuse. The
        # long-token pass above has repaired or replaced every other flagged token; what it left is a base64-looking run, and a hash
        # cut out of one leaves pieces under the screen's length floor, so a run it would have refused passes. It also leaves whole
        # a match that holds one of the `keep` names: the refusal of a name must still find it.
        nonlocal text
        spans = [m.span() for m in screen.PATTERN_BY_KIND["HIGH_ENTROPY_TOKEN"].finditer(text)
                 if screen.is_high_entropy_token(m.group(0))]
        starts = [a for a, _ in spans]
        done = 0

        def sub(m):
            nonlocal done
            i = bisect.bisect_right(starts, m.start()) - 1      # the last flagged span that starts at or before the match
            if ((i >= 0 and spans[i][1] > m.start()) or (i + 1 < len(spans) and starts[i + 1] < m.end())
                    or any(name.search(m.group(0)) for name in keep)):
                return m.group(0)
            done += 1
            return repl

        text = rx.sub(sub, text)
        if done:
            fired.append(kind)

    apply("url", _URL, "a link")
    apply("email", screen.PATTERN_BY_KIND["EMAIL"], "an address")
    apply("email", _EMAIL_TEMPLATE, "an address")
    apply("uuid", screen.PATTERN_BY_KIND["UUID"], "an identifier")
    apply("ip", screen.PATTERN_BY_KIND["IP"], "a network address")
    apply("money", screen.PATTERN_BY_KIND["MONEY"], "an amount")
    apply("path", _WINPATH, "a path")
    for rx in (_PATH_BARE, _PATH_LED, _PATH_ROOT, _PATH_EXT):
        apply("path", rx, "a path")
    apply("file", _FILE, _file_word)
    apply("host", _HOST, "a host")
    apply("id", _ID_RE, _id_word)
    apply("id", _PIPELINE_ID, "a hypothesis")
    apply("hash", _HEX, "a hash")
    if redactions is not None:
        apply("redacted", redactions, "a private name")
    if agent_re is not None:
        apply("agent", agent_re, "an agent")
    apply("command", _SLASH_COMMAND, "a command")
    for rx, word in _PLAIN_WORDS:
        apply("term", rx, _with_case(word))
    # What would still trip the gate's long-token detector, as meaning-preserving as possible:
    # `_name` loses its underscore; a flagged token whose parts are all plain words (`a/b`, `a+b`,
    # `key=value`, `Name/`) gets spaces around its joints; any other flagged slug becomes "an
    # identifier". A base64-looking run is left in place on purpose: the screen refuses it, since
    # it may be a secret, and splitting it first would launder it past the detector.
    apply("identifier", _LEADING_UNDERSCORE, "")

    def _repair(m):
        tok = m.group(0)
        if not screen.is_high_entropy_token(tok):
            return tok
        pieces = [w for part in _COMPOUND_JOINT.split(tok) for w in re.split(r"[-_]", part) if w]
        if _COMPOUND_JOINT.search(tok) and all(_WORDLIKE.fullmatch(w) for w in pieces):
            return _COMPOUND_JOINT.sub(lambda j: f" {j.group(0)} ", tok)
        if re.fullmatch(r"[A-Za-z0-9+/=]+", tok):
            return tok
        return "an identifier"

    apply("identifier", screen.PATTERN_BY_KIND["HIGH_ENTROPY_TOKEN"], _repair)
    # After the long-token pass, so that a token it repaired or replaced is not cut in two before it looks (`NAME=1` spaced into
    # `NAME = 1`, a slug that became "an identifier"). What it left flagged is a base64-looking run, left whole here as well.
    apply_outside_flagged("hash", _HEX_SHORT, "a hash")
    apply_outside_flagged("setting", _SETTING, "a setting", names)
    text = _DOUBLE_ARTICLE.sub(r"\1", text)
    text = _DETERMINER_ARTICLE.sub(r"\1 ", text)
    text = _AN_BEFORE_VOWEL.sub(r"\1n ", text)
    text = re.sub(r"`((?:a|an) (?:" + _PHRASES + r"))`", r"\1", text)
    paragraphs = []
    for para in re.split(r"\n\s*\n", text):
        para = re.sub(r"[ \t]+", " ", para)
        para = re.sub(r" +([,.;:!?])(?=\s|$)", r"\1", para).strip()
        if para:
            paragraphs.append(para)
    return "\n\n".join(paragraphs), sorted(set(fired))


def _letters(data: bytes, n: int) -> str:
    num = int.from_bytes(data[:16], "big")
    out = []
    for _ in range(n):
        num, r = divmod(num, 26)
        out.append(chr(97 + r))
    return "".join(out)


def world_token(env_id: str) -> str:
    """A stable opaque per-world id for contributorIds (distinct-source counting): `mind-` and fourteen letters.
    The gateway scans contributor ids as text, and its secret scan takes any run of 20 or more characters of
    letters, digits and `_-/+=` whose entropy is 4.0 bits or more. These 19 characters are under that floor
    whatever the letters are; sixteen letters (21 characters) were a finding for about one world in seven.
    `commons_send._WORLD_ID` refuses any other shape, and changing it after a world has sent counts that world twice."""
    return "mind-" + _letters(hashlib.sha256(("commons-lane-world:" + env_id).encode("utf-8")).digest(), 14)


def content_hash(pattern: dict) -> str:
    body = {k: pattern[k] for k in ("context", "approach", "outcome", "lesson", "tags")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def signature_for(audience: str, chash: str) -> str:
    return SIGNATURE_PREFIX[audience] + _letters(bytes.fromhex(chash), 16)


_ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")        # [0-9], not \d: \d takes any script's digits


def valid_day(text) -> bool:
    """Whether `text` is a real calendar day written YYYY-MM-DD in ASCII digits."""
    if not (isinstance(text, str) and _ISO_DAY.fullmatch(text)):
        return False
    try:
        _dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def stamp_day(created, today: str) -> str:
    """The day the public stamp carries: the day `created` starts with, when that is a real day that
    is not after `today`; else `today`. The gateway stores the stamp as the contribution time and the
    pages rank by it, so a day in the future would keep a lesson at the top of the newest."""
    day = created[:10] if isinstance(created, str) else ""
    return day if valid_day(day) and day <= today else today


def _cut(text: str, limit: int) -> tuple:
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    stop = max(head.rfind(". "), head.rfind("; "), head.rfind("\n"))
    head = head[:stop + 1] if stop >= limit // 2 else head[:head.rfind(" ")] + " ..."
    return head.strip(), True


_TAG_OK = re.compile(r"[a-z][a-z-]{0,26}[a-z]")        # two to 28 characters: `ci`, a topic word, is two
_FRAMEWORK_ENUMS = {"framework", "domain", "specific", "any"}


def _lane_residuals(text: str, cfg: dict, agent_re) -> list:
    kinds = []
    if _ID_RE.search(text) or _PIPELINE_ID.search(text):
        kinds.append("INTERNAL_ID")
    if agent_re is not None and agent_re.search(text):
        kinds.append("AGENT_NAME")
    if any(rx.search(text) for rx in _SECRETS):
        kinds.append("SECRET")
    for term in cfg["private_terms"]:
        if re.search(_edge_before(term) + re.escape(term) + _edge_after(term), text, re.I):
            kinds.append("PRIVATE_TERM")
            break
    if _AT_DOMAIN.search(text):
        kinds.append("AT_DOMAIN")
    return kinds


def generalize(cand: dict, audience: str, cfg: dict, *, env_id: str, now: str = None) -> dict:
    """The record a reader outside this world would get, or Refused(reason, detail).

    Everything internal is REPLACED first (clean_text), then the result is screened: whatever
    is still concrete, and any private term, refuses the entry. The returned dict has the
    record, its content hash and signature, and `notes` naming each kind of replacement."""
    if audience not in SIGNATURE_PREFIX:
        raise Refused("not_shareable", audience)
    if not env_id:
        raise Refused("no_world_identity")
    # A credential in the source is refused outright, not redacted: cleaning could miss it, and
    # an entry that carries one has a problem the world should fix before anything of it leaves.
    raw = "\n".join([cand["lesson"], cand["body"], *cand["conditions"]])
    if any(rx.search(raw) for rx in _SECRETS):
        raise Refused("secret_in_source")
    size = len(raw) + len(cand["category"])         # all the text that cleaning will read
    if size > MAX_SOURCE_CHARS:                     # refused before any cleaning looks at it: see the constant
        raise Refused("source_too_long", size)
    agent_re = _agent_regex(cfg["agent_names"])
    redactions = _redactions(cfg["redact"])
    notes = set()
    # Names that must not reach a reader in any spelling: the world's own id, which the lane always holds and so needs no
    # config, and each private term of two or more words. A name is its words, and whatever stands between them is not part
    # of it: a hyphen, an underscore, a space, a line break, an apostrophe in either form, an emoji or nothing, in any case
    # (`Rosie's Bakery` is also `Rosies Bakery` and `rosie's-bakery`, and `Willow Hollow` followed by an emoji is also the plain
    # `Willow Hollow`). That matters for a tag, which holds only letters and hyphens: the literal `Willow Hollow` of a config
    # could never see the tag `willow-hollow`. The boundaries are those of a single-word private term: in a text the name is
    # met as a whole token, in a tag (public beside the signature) even as one part of a longer tag. A term of one word, even
    # with marks such as `C++`, is matched as typed by `_lane_residuals`. A name the lane cannot know, such as a display name
    # for the place the world lives in, is the world's to declare under `private_terms`.
    names = []
    for kind, name in [("WORLD_ID", env_id)] + [("PRIVATE_TERM", t) for t in cfg["private_terms"]]:
        parts = [w for w in re.split(r"[\W_]+", unicodedata.normalize("NFKC", name).lower()) if w]
        if parts and (kind == "WORLD_ID" or len(parts) >= 2):
            spelled = r"[\W_]*".join(map(re.escape, parts))
            names.append((kind, re.compile(_edge_before(parts[0]) + spelled + _edge_after(parts[-1]), re.I), re.compile(spelled, re.I)))

    def clean(text):
        out, fired = clean_text(text, agent_re, redactions, [whole for _, whole, _ in names])
        notes.update(fired)
        return out

    lesson, cut = _cut(clean(cand["lesson"]).replace("\n", " "), MAX_LESSON)
    if len(lesson) < MIN_LESSON:
        raise Refused("empty_after_cleaning")
    steps, total = [], 0
    for para in clean(cand["body"]).split("\n\n"):
        para, was_cut = _cut(para, MAX_STEP)
        if was_cut or len(steps) >= MAX_STEPS or total + len(para) > MAX_APPROACH_CHARS:
            notes.add("truncated")
            if was_cut and len(steps) < MAX_STEPS and total + len(para) <= MAX_APPROACH_CHARS:
                steps.append(para)
            break
        steps.append(para)
        total += len(para)
    if not steps:
        raise Refused("empty_after_cleaning")
    if cut:
        notes.add("truncated")
    context = clean("; ".join(cand["conditions"]))
    if not context:
        words = clean(re.sub(r"[^a-z]+", " ", cand["category"].lower()).strip())
        context = words if 3 <= len(words) <= 60 else "general"
    context, was_cut = _cut(context.replace("\n", " "), MAX_CONTEXT)
    if was_cut:
        notes.add("truncated")

    title_words = re.findall(r"[a-z0-9]+", cand["lesson"].lower())
    tags = set(topic_buckets(cand["tags"] + [cand["category"]] + title_words))
    # An agent-operations lesson is members-only, so its entry's own tags stay. A developer-tool lesson's tags are public beside
    # its signature (Lodestar's pages and topic line show a lesson's tags as stored: the commons' owner's read of the gateway and
    # web app code and of the live page, 2026-11-14), and an entry's tags are the words of the world that wrote it: a skill name
    # or an internal label reads as a plain word to every check below. So it keeps the topic words above, the same twelve in
    # every world, and its audience tag. The entry's tags still decide the topic words.
    for raw_tag in (cand["tags"] if audience == "agent-operations" else ()):
        t = raw_tag.lower().strip()
        # A tag is kept only when it is plain letters and hyphens and names nothing internal:
        # no agent name, no redacted name, no private term, no world id, even as one part of the tag.
        if (_TAG_OK.fullmatch(t) and t not in _FRAMEWORK_ENUMS and not _ID_RE.search(t)
                and not (agent_re and agent_re.search(t)) and not (redactions and redactions.search(t))
                and not any(part.search(t) for _, _, part in names)
                and not any(p.lower() in t for p in cfg["private_terms"])):
            tags.add(t)
    # The audience tags always stay, even when the cap bites. They mark the lesson for readers and for
    # any rule the commons adopts later; nothing at the gateway or in the pinned library reads them
    # today (checked 2026-11-13), so what keeps an agent-operations lesson off the public summaries is
    # its opaque signature and the dial, not these tags.
    tags = sorted(set(sorted(tags - set(AUDIENCE_TAGS[audience]))[:MAX_TAGS]) | set(AUDIENCE_TAGS[audience]))

    pattern = {"context": context, "approach": steps, "outcome": cand["outcome"], "lesson": lesson,
               "tags": tags, "signature": "", "sourceTraceIds": [], "contributorIds": [world_token(env_id)]}
    chash = content_hash(pattern)
    signature = signature_for(audience, chash)
    pattern["signature"] = signature
    text = screen.leakage_text(pattern)
    kinds = screen.residual_hits(text) + _lane_residuals(text, cfg, agent_re)
    if screen.secret_findings(text) and "SECRET" not in kinds:
        kinds.append("SECRET")      # the gateway's own secret scan, which the lane's source check does not cover
    # The names are looked for in what a reader sees, and not in the two fields the lane makes from nothing of the
    # lesson (the signature, and `mind-` plus letters for the world): a world named `mind` must not refuse every lesson.
    shown = screen.leakage_text({**pattern, "signature": "", "contributorIds": []})
    kinds += [kind for kind, whole, _ in names if whole.search(shown)]
    if kinds:
        raise Refused(f"residual:{kinds[0]}", sorted(set(kinds)))
    # The gateway keeps this stamp as the lesson's public contribution time and the pages show and
    # rank by it, so it carries the DAY the entry was created and no time of day: the second a lesson
    # was learned says more about the world than a reader needs. A function of the entry alone, so a
    # rebuilt record still matches; with no usable `created`, today's date.
    today = (now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))[:10]
    emitted = stamp_day(cand["created"], today) + "T00:00:00Z"
    return {"record": {"signature": signature, "pattern": pattern, "distinctSources": 1,
                       "emittedAt": emitted, "provenance": PROVENANCE},
            "content_hash": chash, "signature": signature, "notes": sorted(notes)}


# ------------------------------------------------------------------------------ ledger --
def _default_world_dir():
    try:
        from _paths import WORLD_DIR
    except Exception:
        return None
    return Path(WORLD_DIR) if WORLD_DIR else None


def _default_env_id():
    try:
        from _paths import ENVIRONMENT_ID
    except Exception:
        return None
    return str(ENVIRONMENT_ID) if ENVIRONMENT_ID else None


def ledger_path(world_dir=None):
    world = Path(world_dir) if world_dir else _default_world_dir()
    return world / LEDGER_NAME if world else None


def read_rows(world_dir=None) -> list:
    """Every parseable row. An unparseable line is skipped, not fatal: one torn line must not
    hide the rest of an append-only ledger."""
    path = ledger_path(world_dir)
    if path is None or not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def row_ts(row) -> str:
    """The sort key for a ledger row: its `ts` when that is text, else "" (a hand-edited row with a
    number there must not make every later read raise)."""
    ts = row.get("ts")
    return ts if isinstance(ts, str) else ""


def ledger_state(world_dir=None, rows=None) -> tuple:
    """(latest entry row per key, the newest sweep row or None, the earliest baseline `ts` or
    None), by `ts`. `rows` is a read the caller already made (read_rows), so one look at the
    ledger answers several questions."""
    rows = read_rows(world_dir) if rows is None else rows
    latest = {}
    for row in sorted((r for r in rows if r.get("op") == "entry" and isinstance(r.get("key"), str) and r["key"]),
                      key=row_ts):
        latest[row["key"]] = row
    sweeps = sorted((r for r in rows if r.get("op") == "sweep"), key=row_ts)
    baselines = sorted(r["ts"] for r in rows if r.get("op") == "baseline" and isinstance(r.get("ts"), str) and r["ts"])
    return latest, (sweeps[-1] if sweeps else None), (baselines[0] if baselines else None)


def _now():
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")


def contributed_today(rows, today: str) -> int:
    """How many `contributed` rows carry a `ts` on the day `today` (YYYY-MM-DD). The send stage's
    cap and `status` both read it here, so they cannot count differently."""
    return sum(1 for r in rows if r.get("op") == "entry" and r.get("status") == "contributed"
               and isinstance(r.get("ts"), str) and r["ts"][:10] == today)


def egress_verdict() -> tuple:
    """("allow" | "deny" | "unavailable", detail): this world's dial as _paths resolves it, the
    value commons-policy-check.sh prints. selective and public allow; private denies; a dial that
    cannot be read is `unavailable`, which a real sweep refuses on rather than reading as private."""
    try:
        import _paths
        policy = str(_paths.COMMONS_POLICY)
    except Exception as exc:
        return "unavailable", f"COMMONS_POLICY could not be resolved ({type(exc).__name__})"
    return ("allow" if policy in ("selective", "public") else "deny"), policy


def admitted(created: str, cutoff: str) -> bool:
    """Whether an entry made at `created` is at or after `cutoff`. A bare date counts as the START
    of its day (an entry that cannot say when in the day it was made is not later than a cutoff
    inside that day), and a missing or unreadable date is never admitted."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}:\d{2}))?", created or "")
    return bool(m) and f"{m.group(1)}T{m.group(2) or '00:00:00'}" >= cutoff[:19]


def sweep(world_dir, entries: dict, *, cfg=None, env_id=None, dry_run=False, agent=None, sid=None, now=None,
          since=None) -> dict:
    """Classify, generalize and screen every admitted active entry in `entries` ({source:
    [records]}), append the rows that changed and one sweep row, and return
    {"rows": [...], "summary": {...}}. Idempotent: an entry whose source and rules are unchanged
    since its latest row is skipped.

    ADMISSION: an entry with no row yet is evaluated only when it was created at or after the
    cutoff: `since` (a caller's preview), else config `since`, else the baseline row. With none of
    the three this is the world's first sweep: it writes the baseline (now) and evaluates nothing."""
    cfg = cfg if cfg is not None else effective_config(world_dir)
    env_id = env_id if env_id is not None else _default_env_id()
    now = now or _now()
    rhash = rules_hash(cfg)
    latest, _, baseline = ledger_state(world_dir)
    cutoff = since or cfg.get("since") or baseline
    first_sweep = cutoff is None
    if first_sweep:
        entries = {}
    taken = {r["content_hash"]: r["key"] for r in latest.values()
             if r.get("status") in ("screened", "contributed") and isinstance(r.get("content_hash"), str) and r["content_hash"]}
    who = {"agent": agent or os.environ.get("MIND_AGENT") or None, "session_id": sid or os.environ.get("MIND_SID") or None}
    new_rows, not_shared, refused, stats = [], Counter(), Counter(), Counter()
    for source in SOURCES:
        for entry in entries.get(source, []):
            cand = make_candidate(source, entry)
            if cand is None:
                stats["inactive"] += 1
                continue
            prev = latest.get(cand["key"])
            if prev is None and not admitted(cand["created"], cutoff):
                stats["before_cutoff"] += 1
                continue
            stats["evaluated"] += 1
            audience, why = classify(cand, cfg)
            if audience == "domain":
                not_shared[why] += 1
                if prev and prev.get("status") in ("screened", "duplicate") and prev.get("reason") != why:
                    new_rows.append({"ts": now, "op": "entry", "key": cand["key"], "source": source, "src_id": cand["src_id"],
                                     "src_hash": cand["src_hash"], "rules_hash": rhash, "audience": "domain",
                                     "status": "refused", "reason": why, **who})
                    refused[why] += 1
                elif prev and prev.get("status") == "contributed":
                    stats["contributed_now_unshareable"] += 1
                continue
            if prev and prev.get("src_hash") == cand["src_hash"] and prev.get("rules_hash") == rhash:
                stats["unchanged"] += 1
                continue
            base = {"ts": now, "op": "entry", "key": cand["key"], "source": source, "src_id": cand["src_id"],
                    "src_hash": cand["src_hash"], "rules_hash": rhash, "audience": audience, **who}
            try:
                gen = generalize(cand, audience, cfg, env_id=env_id, now=now)
            except Refused as exc:
                row = {**base, "status": "refused", "reason": exc.reason, "detail": exc.detail}
                refused[exc.reason] += 1
            else:
                if prev and prev.get("status") == "contributed" and prev.get("content_hash") == gen["content_hash"]:
                    # Sent, and it would be sent again exactly as it was. A new row would write `screened` over `contributed`
                    # (the counts then say nothing was contributed, and the next send calls the lesson a duplicate of itself).
                    # The send stage never sends it twice: it reads every contributed row ever.
                    stats["unchanged"] += 1
                    continue
                row = {**base, "content_hash": gen["content_hash"], "signature": gen["signature"], "notes": gen["notes"]}
                other = taken.get(gen["content_hash"])
                if other and other != cand["key"]:
                    row.update(status="duplicate", duplicate_of=other)
                else:
                    row["status"] = "screened"
                    taken[gen["content_hash"]] = cand["key"]
            stats[row["status"]] += 1
            new_rows.append(row)
    if first_sweep:
        new_rows.append({"ts": now, "op": "baseline", **who})
    summary = {"ts": now, "op": "sweep", "rules_hash": rhash, "evaluated": stats["evaluated"],
               "inactive": stats["inactive"], "unchanged": stats["unchanged"], "screened": stats["screened"],
               "duplicate": stats["duplicate"], "refused": dict(refused), "not_shared": dict(not_shared),
               "before_cutoff": stats["before_cutoff"], "cutoff": (cutoff or now)[:19], "baseline_set": first_sweep,
               "contributed_now_unshareable": stats["contributed_now_unshareable"], "dry_run": bool(dry_run), **who}
    if not dry_run:
        path = ledger_path(world_dir)
        if path is None:
            raise OSError("no world directory resolved (set WORLD_PATH or pass world_dir)")
        from _fileops import locked_append_jsonl_many
        locked_append_jsonl_many(str(path), new_rows + [summary])
    return {"rows": new_rows, "summary": summary}


def status(world_dir=None, cfg=None) -> dict:
    rows = read_rows(world_dir)
    latest, last, baseline = ledger_state(rows=rows)
    sends = sorted((r for r in rows if r.get("op") == "send"), key=row_ts)
    cfg = cfg if cfg is not None else effective_config(world_dir)
    rhash = rules_hash(cfg)
    # A hand-edited row can hold a list or a number there; a Counter hashes what it counts.
    by_status = Counter(r["status"] for r in latest.values() if isinstance(r.get("status"), str))
    refused = Counter(r["reason"] if isinstance(r.get("reason"), str) else "unreadable"
                      for r in latest.values() if r.get("status") == "refused")
    verdict, dial = egress_verdict()
    cutoff = cfg.get("since") or baseline
    return {"queued": len(latest), "screened": by_status["screened"], "contributed": by_status["contributed"],
            "duplicate": by_status["duplicate"], "refused": sum(refused.values()), "refused_by_reason": dict(refused),
            "sent_today": contributed_today(rows, _now()[:10]), "daily_cap": cfg["daily_cap"],
            "last_send": sends[-1].get("ts") if sends else None, "last_tier": sends[-1].get("tier") if sends else None,
            # A contributed row keeps the rules it was sent under: the sweep leaves it alone when it would be sent as it was.
            "stale_rules": sum(1 for r in latest.values() if r.get("rules_hash") != rhash and r.get("status") != "contributed"),
            "not_shared_last_sweep": (last or {}).get("not_shared", {}), "last_sweep": (last or {}).get("ts"),
            "dial": dial, "dial_verdict": verdict, "config_present": cfg["present"],
            "baseline": baseline, "cutoff": cutoff[:19] if cutoff else None,
            "cutoff_from": "config since" if cfg.get("since") else ("baseline" if baseline else None),
            "rules_hash": rhash, "screen": screen.SCREEN_SOURCE, "screen_complete": screen.SCREEN_COMPLETE}


# ------------------------------------------------------------------------------- CLI --
def read_store(source: str, agent: str) -> list:
    from _runtime_bash import bash_cmd
    script = HERE / READERS[source]
    r = subprocess.run(bash_cmd(script, "--active"), capture_output=True, text=True, timeout=READ_TIMEOUT,
                       env={**os.environ, "MIND_AGENT": agent})
    if r.returncode != 0:
        raise RuntimeError(f"{script.name} rc={r.returncode}: {r.stderr.strip()[-200:]}")
    data = json.loads(r.stdout)
    if not isinstance(data, list):
        raise RuntimeError(f"{script.name} returned a {type(data).__name__}, not a list")
    return data


def _print_sweep(result: dict) -> None:
    s = result["summary"]
    print(f"[commons-lane] sweep{' (dry run: no rows written)' if s['dry_run'] else ''}: "
          f"evaluated {s['evaluated']}, unchanged {s['unchanged']}, inactive {s['inactive']}")
    if s["baseline_set"]:
        print(f"[commons-lane] no cutoff yet: {'a real sweep would set' if s['dry_run'] else 'set'} the baseline at "
              f"{s['cutoff']} and evaluated nothing. Lessons created from then on are queued; `since:` in "
              f"{CONFIG_NAME} admits older ones, and `queue --dry-run --since DATE` previews that.")
    else:
        print(f"[commons-lane] cutoff {s['cutoff']}: {s['before_cutoff']} entries older than it were not admitted")
    print(f"[commons-lane] new: screened {s['screened']}, duplicate {s['duplicate']}, "
          f"refused {sum(s['refused'].values())}" + (f" {s['refused']}" if s["refused"] else ""))
    print(f"[commons-lane] kept in this world by classification: {sum(s['not_shared'].values())} {s['not_shared'] or ''}".rstrip())
    if s["contributed_now_unshareable"]:
        print(f"[commons-lane] WARN: {s['contributed_now_unshareable']} contributed entr(ies) now classify as not shareable; "
              "a contribution is not unsent by this lane")
    print("[commons-lane] nothing was sent: this stage has no network code.")


_DIAL_NOTE = {"allow": " (a sweep may run)", "deny": " (OFF: a sweep is refused)", "unavailable": " (a sweep is refused)"}


def _print_status(st: dict) -> None:
    print(f"[commons-lane] queued {st['queued']}: screened {st['screened']}, contributed {st['contributed']}, "
          f"duplicate {st['duplicate']}, refused {st['refused']}")
    for reason, n in sorted(st["refused_by_reason"].items(), key=lambda kv: -kv[1]):
        print(f"[commons-lane]   refused {reason}: {n}")
    for reason, n in sorted(st["not_shared_last_sweep"].items(), key=lambda kv: -kv[1]):
        print(f"[commons-lane]   kept in this world (last sweep) {reason}: {n}")
    print(f"[commons-lane] last sweep: {st['last_sweep'] or 'never'}; rows under older rules: {st['stale_rules']}")
    print(f"[commons-lane] sent today: {st['sent_today']} of {st['daily_cap']}; last send: {st['last_send'] or 'never'}"
          + (f" (gateway tier {st['last_tier']})" if st["last_tier"] else ""))
    print(f"[commons-lane] dial: {st['dial']}" + _DIAL_NOTE[st["dial_verdict"]])
    print(f"[commons-lane] config: {'present' if st['config_present'] else f'absent (a real sweep is refused until {CONFIG_NAME} exists; `commons-lane.sh arm` creates it)'}")
    print("[commons-lane] admission: " + (f"entries created at or after {st['cutoff']} ({st['cutoff_from']})" if st["cutoff"]
                                         else "no cutoff yet: the first real sweep sets the baseline and queues nothing"))
    print(f"[commons-lane] screen: {st['screen']}" + ("" if st["screen_complete"] else "  (PARTIAL: a send is refused)"))


def _print_arm(result: dict) -> None:
    tick = result["config"]["tick"]
    print(f"[commons-lane] arm: {'created' if result['written'] else 'dry run, nothing written. Would create'} {result['path']}")
    print(result["text"], end="")
    print(f"[commons-lane] {tick['agent']} runs the sweep for this world every {tick['every_minutes']} minutes "
          "(0 = every iteration). The tick queues for real and only REPORTS what a send would do (send: false).")
    verdict, detail = egress_verdict()
    print(f"[commons-lane] dial: {detail}" + _DIAL_NOTE[verdict])
    print("[commons-lane] sending stays closed until you set tick.send to true by hand, after reading the tick log "
          f"(core/logs/commons-lane-tick-{tick['agent']}.jsonl). The send stage also needs this world's own key and a "
          "gateway tier that permits it.")
    if result["written"]:
        print(f"[commons-lane] on an own-cloud box, confirm the store holds it: bash core/scripts/backend-cat.sh head "
              f"{result['path']} --exit-on-drift")
    else:
        print("[commons-lane] add --write to create it.")


def _print_add_term(result: dict) -> None:
    """What `add-term` did, by count: it never prints the term, so its output is safe to log wherever the caller logs."""
    held = len(result["config"]["private_terms"])
    if not result["added"]:
        print(f"[commons-lane] add-term: {result['path']} already holds this term ({held} held); nothing was written")
    elif result["written"]:
        print(f"[commons-lane] add-term: added a private term to {result['path']} ({held} held, {held - 1} before); "
              "every earlier term and every other key is as it was")
        print(f"[commons-lane] on an own-cloud box, confirm the store holds it: bash core/scripts/backend-cat.sh head "
              f"{result['path']} --exit-on-drift")
    else:
        print(f"[commons-lane] add-term: dry run, nothing written. Would add a private term to {result['path']} "
              f"({held} held after, {held - 1} before)")
        print("[commons-lane] add --write to add it.")


def _cmd_add_term(args, world) -> int:
    if len(args.private_term) != 1:         # a second --private-term would otherwise be dropped without a word
        print("[commons-lane] REFUSED: add-term takes exactly one --private-term per call", file=sys.stderr)
        return 2
    try:
        result = add_private_term(world, args.private_term[0], write=args.write)
    except ArmRefused as exc:
        print(f"[commons-lane] REFUSED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:        # the write or its read-back failed: say so, exit 1, never a traceback
        print(f"[commons-lane] ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    _print_add_term(result)
    return 0


def _cmd_arm(args, world) -> int:
    try:
        result = arm(world, agent=args.agent, every_minutes=args.every_minutes, categories=args.never_leave_category,
                     tags=args.never_leave_tag, private_terms=args.private_term, redact=args.redact,
                     nothing_private=args.nothing_private, write=args.write)
    except ArmRefused as exc:
        print(f"[commons-lane] REFUSED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:        # the write or its read-back failed: say so, exit 1, never a traceback
        print(f"[commons-lane] ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    _print_arm(result)
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):     # `arm` prints after it writes: a console that cannot encode a
        try:                                    # character must not turn a finished command into a traceback
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(prog="commons-lane", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("queue", help="classify, generalize and screen the world's lessons (sends nothing)")
    q.add_argument("--dry-run", action="store_true", help="evaluate and print; write no ledger rows")
    q.add_argument("--source", choices=SOURCES + ("all",), default="all")
    q.add_argument("--since", help="preview only, with --dry-run: admit entries created at or after DATE "
                                   f"(the real cutoff is `since:` in {CONFIG_NAME})")
    q.add_argument("--json", action="store_true")
    s = sub.add_parser("status", help="per-world counts from the ledger")
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("arm", help=f"create this world's {CONFIG_NAME} on your say-so (a dry run unless --write)")
    a.add_argument("--agent", required=True, help="the one agent whose loop runs the sweep for this world (tick.agent)")
    a.add_argument("--every-minutes", type=int, default=TICK_DEFAULTS["every_minutes"],
                   help="minutes between sweeps; 0 is every iteration")
    a.add_argument("--never-leave-category", action="append", default=[], metavar="CATEGORY",
                   help="entries in this category never leave this world (repeatable)")
    a.add_argument("--never-leave-tag", action="append", default=[], metavar="TAG",
                   help="entries with this tag never leave this world (repeatable)")
    a.add_argument("--private-term", action="append", default=[], metavar="TERM",
                   help="a word whose presence refuses an entry (repeatable)")
    a.add_argument("--redact", action="append", default=[], metavar="REGEX",
                   help="a regex replaced by 'a private name': host names and code names (repeatable)")
    a.add_argument("--nothing-private", action="store_true",
                   help="state that this world has nothing to put in any of those four lists")
    a.add_argument("--write", action="store_true", help="create the file (without it, print what would be written)")
    t = sub.add_parser("add-term", help=f"add one private term to this world's EXISTING {CONFIG_NAME}, keeping the rest "
                                        "(a dry run unless --write)")
    t.add_argument("--private-term", action="append", default=[], required=True, metavar="TERM",
                   help="the word or name whose presence refuses an entry; give it as --private-term=TERM when it starts with a dash")
    t.add_argument("--write", action="store_true", help="write the file (without it, say what would change)")
    args = ap.parse_args(argv)
    world = _default_world_dir()
    if args.cmd == "arm":           # before the config is read: an existing config, broken or not, is a refusal to arm
        return _cmd_arm(args, world)
    if args.cmd == "add-term":      # likewise: it reads and checks the config itself, and refuses one the loader refuses
        return _cmd_add_term(args, world)
    try:
        cfg = effective_config(world)
        since = _normalize_since(args.since) if args.cmd == "queue" and args.since else None
    except ConfigError as exc:
        print(f"[commons-lane] REFUSED: {exc}", file=sys.stderr)
        return 2
    if args.cmd == "status":
        st = status(world, cfg)
        print(json.dumps(st, indent=1, sort_keys=True)) if args.json else _print_status(st)
        return 0
    if since and not args.dry_run:
        print(f"[commons-lane] REFUSED: --since is a preview flag; set `since:` in {CONFIG_NAME} to change what is admitted",
              file=sys.stderr)
        return 2
    if not args.dry_run:
        verdict, detail = egress_verdict()
        if verdict == "unavailable":
            print(f"[commons-lane] REFUSED: {detail}", file=sys.stderr)
            return 2
        if verdict == "deny":
            print(f"[commons-lane] OFF: this world's dial is {detail}; nothing was read, queued or written.")
            return 0
        if not cfg["present"]:
            print(f"[commons-lane] REFUSED: this world has no {CONFIG_NAME}. Create it (an empty mapping is valid) so what "
                  "must never leave is stated, not assumed; `commons-lane.sh arm` writes one, and `queue --dry-run` runs "
                  "without it.", file=sys.stderr)
            return 2
    agent = os.environ.get("MIND_AGENT") or ""
    if not agent:
        print("[commons-lane] REFUSED: no bound agent (MIND_AGENT is unset)", file=sys.stderr)
        return 2
    entries, rc = {}, 0
    for source in (SOURCES if args.source == "all" else (args.source,)):
        try:
            entries[source] = read_store(source, agent)
        except Exception as exc:
            print(f"[commons-lane] ERROR: could not read {source}: {exc}", file=sys.stderr)
            rc = 1
    if not entries:
        return rc or 1
    result = sweep(world, entries, cfg=cfg, dry_run=args.dry_run, since=since)
    print(json.dumps(result["summary"], indent=1, sort_keys=True)) if args.json else _print_sweep(result)
    return rc


if __name__ == "__main__":
    sys.exit(main())
