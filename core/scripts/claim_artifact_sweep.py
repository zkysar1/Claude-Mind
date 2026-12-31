#!/usr/bin/env python3
"""claim_artifact_sweep.py — find EVERY artifact asserting a falsified claim.

Mechanises guard-1710: when a measurement falsifies a claim, sweep for every
artifact that still asserts it and fix them in the SAME change. Recording the
correction in ONE artifact while another keeps emitting the old claim leaves a
half-corrected state that is worse than no correction, because the stale copy
is what the next reader finds.

The procedure is deterministic given the claim's distinctive tokens, which is
why this is a `utility` mechanisation and not a judgment call:

  1. grep the tokens across the FULL surface set (below)
  2. classify each hit  ASSERTS / ALREADY_CORRECTED / UNRELATED (EVIDENCE on history surfaces)
  3. recommend a correction SHAPE per hit (edit-in-place vs qualify-in-place)

Step 2 is the load-bearing one. A raw grep emits false edit targets — the same
words used in an unrelated sentence, or a line that ALREADY carries the
retraction. Editing either is a fresh defect.

SURFACE SET: REGISTRY below is the declared list (g-378-19373), one row per surface with its root,
globs, unit and reading shape: the knowledge tree and its index, beliefs and strategies,
conventions, framework config, rules, skills, scripts and their tests, the daemon source, the domain
scripts, the Program, the world's living files, docs, config, readings and team state, the reasoning
bank, guardrails, goals, hypotheses, pattern signatures, evolution streams (hits there are EVIDENCE:
history is never edited), the board, every agent's queue, Self, notes, index rows, config and session
YAML, the meta store and, when named, a product repo and a directory of SAVED published pages.
EXCLUSIONS names what no row reads, with the reason. A census compares each root's children with the
files the rows read: an unread child no rule names is UNREGISTERED and the verdict is never CLEAN.

The big stores are read row by row, and a row that only shares words with the claim is COUNTED,
not listed (coverage unrelated_unlisted). What a run did not scan is named in not_scanned_surfaces
and on the NOT SCANNED block: a CLEAN verdict covers only what was read (g-378-19373, guard-2529).

The reasoning bank is the easiest to miss and the worst to leave stale: an rb
`when_to_use` fires at the exact decision the stale claim would misinform. In
g-335-392 rb-5545 surfaced ONLY because an unrelated protocol step happened to
mandate a duplicate check — luck, not coverage. Mechanising that is the point.

POSITIVE CONTROL: every surface reports how many records/files it actually
scanned. A surface that scanned 0 is reported as UNREADABLE, never as "clean"
(rb-245 / guard-1102 — a zero measured through a failed path is vacuous, and
this tool exists to prevent exactly that class of error).

RE-RUN COMPARISON (the skill's Step 6): `--save FILE` writes the first run's JSON;
a re-run with `--baseline FILE [--same-words FILE]` reports, per (surface, path),
which ASSERTS artifacts moved (to ALREADY_CORRECTED or out of the hits) and which
remain, and exits 5 when a remaining one is not on the same-words list or a new
ASSERTS appeared (exit 3 and 4 still take precedence).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import sys
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _paths import PROJECT_ROOT, WORLD_DIR, META_DIR, SESSION_DIRNAME, SESSIONS_DIRNAME  # type: ignore
except Exception:  # pragma: no cover - fallback for hermetic tests
    SESSION_DIRNAME, SESSIONS_DIRNAME = "session", "sessions"
    PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
    WORLD_DIR = Path(os.environ.get("MIND_WORLD", PROJECT_ROOT / ".mind-data" / "world"))
    META_DIR = Path(os.environ.get("MIND_META", PROJECT_ROOT / ".mind-data" / "meta"))

# A hit is ALREADY_CORRECTED when one of these sits near the matched tokens.
# Deliberately generous: a false ALREADY_CORRECTED costs a second look, while a
# false ASSERTS costs an edit that re-breaks a corrected artifact.
RETRACTION_MARKERS = re.compile(
    r"\b(falsifi\w*|refut\w*|retract\w*|correct(?:ed|ion)|supersed\w*|"
    r"no longer (?:true|valid|correct|holds)|turned out|was wrong|"
    r"NOT the reason|not the case|disprov\w*|obsolete|stale|deprecated|"
    r"do not (?:re-?implement|reuse|trust)|never (?:was|held))\b",
    re.IGNORECASE,
)

# Stores whose records must be MARKED, never removed (guard-1072: union-by-id
# merge handlers have no tombstone, so a pop silently resurrects on next merge).
MARK_NEVER_REMOVE = {"reasoning_bank", "guardrails", "goals", "goals_agent_queue", "hypotheses",
                     "pattern_signatures", "world_records"}

# The goal fields the sweep reads, on the world surface and on every agent queue ().
# MEASURED, not assumed (rb-245), 2026-11-23, python3 over world/aspirations.jsonl plus every
# agents/*/aspirations.jsonl (6 files, 43,803,443 bytes, 5,376 goals): progress_note=2758
# (16,887,775 chars), outcome_note=686, verify_summary=1, verification_summary=0. progress_note is
# where an executor records interim conclusions, so leaving it out left most of the narrative
# surface unread.
_GOAL_FIELDS = ["title", "description", "motivation", "progress_note",
                "outcome_note", "verify_summary", "verification_summary"]
# : the canonical narrative-carrying goal fields and the split of which this sweep
# reads. `verification.preconditions[].description` (string form included) is read as of this
# fix: the 2026-11-23 relay measured a falsified claim standing in a precondition description
# while the sweep printed CLEAN. The remaining narrative fields stay UNREAD — so the coverage
# table names them, counts how many scanned records carry content in one, and the verdict
# answers INCOMPLETE_FIELDS instead of CLEAN when it does (guard-3489's design-time complement:
# a CLEAN verdict may only claim the fields it actually read).
_GOAL_NARRATIVE_FIELDS = {
    "title", "description", "motivation", "progress_note", "outcome_note",
    "verify_summary", "verification_summary", "release_negatives", "fire_when",
    "verification.preconditions", "verification.verification_hint",
    "verification.outcomes_agent_leg",
}
_GOAL_FIELDS_READ = set(_GOAL_FIELDS) | {"verification.preconditions"}
_GOAL_FIELDS_UNREAD = sorted(_GOAL_NARRATIVE_FIELDS - _GOAL_FIELDS_READ)
# An APPEND-ORDERED field is classified block by block, and the LAST block that speaks to the claim
# decides (guard-5556: a later section stands over an earlier one). One retraction marker anywhere
# in a 15,000-char note must not mask a block that still asserts the claim, and a later block that
# corrects an earlier one has landed the retraction. Blocks end at an `[appended:<marker>]` line;
# a block without its own marker merges into the next (guard-6707), so the split is approximate.
_APPEND_ORDERED_FIELDS = {"progress_note"}
_APPEND_MARKER_LINE = re.compile(r"^\[appended:[^\]]*\][ \t]*$", re.M)


# Vendored/build trees carry no authored claims and will exhaust the per-surface
# cap before a single first-party file is reached (measured: a product repo hit
# the 4000 cap almost entirely on node_modules). .history holds the superseded
# copies of governed files by design: a record of what WAS believed, never an
# artifact to correct ().
EXCLUDE_DIRS = {"node_modules", ".git", "dist", "build", ".next", ".venv",
                "venv", "vendor", "__pycache__", ".mypy_cache", ".pytest_cache",
                "coverage", ".turbo", "out", "target", ".history"}

# Files per text surface before a surface reads TRUNCATED. It was 4000 until 2026-12-19, when one
# agent's notes alone held 3,968 files and the knowledge tree 3,451: thirty-two more notes and every
# default run would have exited 4. 20,000 is five times the largest surface measured then; vendor
# trees are excluded before the count starts.
DEFAULT_LIMIT = 20000

# Telemetry that is not narrative: one row per gate firing, free text only in a short override
# reason. Named in the coverage and counted, never silently left out (guard-2529): on the
# 2026-12-19 measure it was 735 MB of the meta store's 774 MB of JSONL, in 127 files.
META_LOG_EXCLUDE_PREFIX = "gate-firings"
# Receipts of who READ a channel (board.md), not posts, so not claims.
BOARD_READS_SUFFIXES = ("-reads.jsonl", "-reads-archive.jsonl")
# The JSONL indexes beside an agent's notes; retrieval serves their summaries to agents.
AGENT_RECORD_FILES = ("experience.jsonl", "experience-archive.jsonl", "journal.jsonl", "insights.jsonl")


def _iter_text_files(root: Path, patterns, limit=None, skip=()):
    """Files under root matching any glob, vendor dirs excluded. Deterministic.

    Returns (files, truncated). `truncated` is load-bearing: a capped scan that
    reports only its count reads exactly like a complete one, which is the
    failure this whole tool exists to prevent (guard-1760).
    """
    seen = []
    if not root.exists():
        return [], False
    for pat in patterns:
        try:
            seen.extend(sorted(root.glob(pat)))
        except Exception:
            continue
    uniq, out, truncated = set(), [], False
    for p in seen:
        if p in uniq or not p.is_file():
            continue
        # Vendor and history dirs are judged BELOW the root. The whole absolute path used to be
        # tested, so a root that itself sat under a directory named build, out or target scanned 0
        # files with no error and read as an informative empty zero (measured 2026-12-19).
        if EXCLUDE_DIRS & set(p.relative_to(root).parts[:-1]):
            continue
        if skip and p.relative_to(root).parts[0] in skip:
            continue
        uniq.add(p)
        out.append(p)
        if limit and len(out) >= limit:
            truncated = True
            break
    return out, truncated


def _read(p: Path):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None


def _jsonl_records(path: Path):
    """Read a JSONL store. Returns (records, error). Never raises."""
    if not path.exists():
        return [], f"missing: {path}"
    out = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception as exc:
        return [], f"unreadable: {exc}"
    return out, None


# The mark that opens a continuation line of a wrapped comment or quote: #, >, //, /*, * and --.
# A plain - is NOT one: it opens a list item, which is a new thought and not a wrapped line.
_WRAP_MARK = re.compile(r"^[ \t]*(?:(?:#+|>+|//+|/\*+|\*+|--+)[ \t]*)*")


def _flat_view(low):
    """The lowercased lines as ONE string, and the offset where each line's body begins.

    A line break (and the comment or quote mark that opens the next line) becomes a single space,
    so a phrase a writer wrapped mid-way reads as it was meant. A blank line, or a bare mark, ends
    the paragraph: no phrase is matched across it.
    """
    parts, starts, pos, joined = [], [], 0, False
    for ln in low:
        body = " ".join(_WRAP_MARK.sub("", ln).split())
        if not body:
            parts.append("\n")
            pos += 1
            starts.append(pos)
            joined = False
            continue
        if joined:
            parts.append(" ")
            pos += 1
        starts.append(pos)
        parts.append(body)
        pos += len(body)
        joined = True
    return "".join(parts), starts


def _add_wrapped(per_line, low, low_text, toks):
    """Anchor each multi-word token a line break splits on the line where it STARTS.

    Measured 2026-12-19: a strategic-scan skill wraps a comment so a count and its noun fall on two
    lines behind a '# ' mark, and a scan that looks one line at a time never anchors the phrase, so
    a claim written that way was invisible to every surface.
    """
    flat = starts = None
    for t, tl in toks:
        words = tl.split()
        if len(words) < 2 or not all(w in low_text for w in words):
            continue
        if flat is None:
            flat, starts = _flat_view(low)
        phrase = " ".join(words)
        at = flat.find(phrase)
        while at >= 0:
            per_line[bisect_right(starts, at) - 1].add(t)
            at = flat.find(phrase, at + 1)


def _windows(text, tokens, radius):
    """Yield (line_no, excerpt, matched_tokens) for regions where tokens cluster."""
    low_text = text.lower()
    toks = [(t, t.lower()) for t in tokens]
    # One pass over the whole text first: nearly every file holds none of the tokens' words, and a
    # per-line scan of those is the cost that tens of thousands of notes and rows could not carry.
    # A token can match only where every one of its words occurs.
    if not any(all(w in low_text for w in tl.split()) for _, tl in toks if tl.split()):
        return []
    lines = text.splitlines()
    low = low_text.splitlines()
    if len(low) != len(lines):  # lower() adds no line break; never trust a length, though
        low = [ln.lower() for ln in lines]
    per_line = [{t for t, tl in toks if tl in ln} for ln in low]
    _add_wrapped(per_line, low, low_text, toks)
    hits = []
    for i, matched in enumerate(per_line):
        if not matched:
            continue
        lo, hi = max(0, i - radius), min(len(lines), i + radius + 1)
        near = set().union(*per_line[lo:hi])
        hits.append((i + 1, "\n".join(lines[lo:hi]), sorted(near), lines[i].strip(), (lo + 1, hi)))
    return hits


def _merge_adjacent(hits, gap=6):
    """Collapse hits whose line numbers are within `gap` — one artifact region."""
    if not hits:
        return []
    hits = sorted(hits, key=lambda h: h[0])
    out = [hits[0]]
    for h in hits[1:]:
        if h[0] - out[-1][0] <= gap:
            prev = out[-1]
            out[-1] = (prev[0], prev[1], sorted(set(prev[2]) | set(h[2])), prev[3],
                       (prev[4][0], max(prev[4][1], h[4][1])))
        else:
            out.append(h)
    return out


def _excerpt(text, matched_tokens, width=240, lead=40):
    """The stretch of `text` a reader triages from: its head, or the stretch that shows more
    of the matched tokens.

    g-378-19339 (2026-12-19): the excerpt was always the head of the unit, and the head of a
    long unit can hold none of the words that made it a hit. A 574-character index summary
    matched on a word at character 472, its 240-character excerpt showed none of the matched
    words, and a reader triaging 318 candidates passed over a living copy. Measured on that
    run: 26 of the 244 ASSERTS excerpts on the text and index surfaces showed no matched
    token. Candidate stretches start `lead` characters before each token's first occurrence;
    the one showing the most distinct tokens wins and the head wins a tie, so a unit whose
    head shows them is unchanged. A stretch that is not the head opens with "...".
    """
    low = text.lower()
    toks = [t.lower() for t in matched_tokens]

    def stretch(start):
        return text[:width] if start == 0 else "..." + text[start:start + width - 3]

    starts = {0} | {max(0, i - lead) for i in (low.find(t) for t in toks) if i >= 0}
    return stretch(min(starts, key=lambda s: (-sum(t in stretch(s).lower() for t in toks), s)))


def classify(excerpt, matched_tokens, all_tokens, min_tokens):
    """ASSERTS | ALREADY_CORRECTED | UNRELATED, plus the reason.

    The three-way split is the whole value over a raw grep:
      UNRELATED         -> same words, not this claim. Do NOT edit.
      ALREADY_CORRECTED -> the retraction already landed here. Do NOT re-edit.
      ASSERTS           -> still states the falsified claim. THIS is the work.
    """
    n = len(matched_tokens)
    required = min(min_tokens, len(all_tokens))
    if n < required:
        return "UNRELATED", (
            f"only {n}/{len(all_tokens)} distinct token(s) co-occur "
            f"(needs {required}) — same words, different subject"
        )
    m = RETRACTION_MARKERS.search(excerpt)
    if m:
        return "ALREADY_CORRECTED", (
            f"retraction marker {m.group(0)!r} within the window — "
            "already carries the correction; re-editing would be a fresh defect"
        )
    return "ASSERTS", f"{n}/{len(all_tokens)} tokens co-occur with no retraction marker nearby"


def correction_shape(surface):
    """guard-1072: union-by-id stores must be MARKED, never removed."""
    # Per-agent queues are named goals_agent_<name> — prefix-match, or every
    # peer queue silently loses the never-remove warning it most needs.
    if surface in MARK_NEVER_REMOVE or surface.startswith("goals_agent"):
        return (
            "qualify-in-place (amend the record) or mark retired — "
            "NEVER pop/remove: union-by-id merge has no tombstone (guard-1072)"
        )
    if surface == "tree_index":
        # An index summary is a field of the tree index: never a hand edit (guard-740).
        return ("set it with tree-update.sh --set <key> summary <value>, then regenerate "
                "the summary cache with load-tree-summary.sh (guard-740)")
    if surface == "world_program" or surface.startswith("self_agent"):
        # The evolution hook records each edit of the Program or a Self as a stub.
        return ("edit-in-place, then finalize the stub the edit leaves with "
                "evolution-complete.sh")
    if surface == "board":
        # A post is never edited (board.md: append-only), so the correction IS a later reply.
        return ("post a REPLY with board-post.sh --reply-to <msg-id> that opens with a correction word "
                "(CORRECTION, RETRACTED, SUPERSEDED): a board post is append-only and is never edited, "
                "and this sweep reads that reply as the correction (rb-102296)")
    if surface.startswith("agent_notes"):
        return ("qualify in place: add a dated CORRECTED line beside the asserting sentence and keep "
                "the note, which records what was believed then (rb-12173 step 4)")
    if surface.startswith("agent_records"):
        return ("qualify-in-place through the store's own script (experience-update-field.sh, "
                "journal-update.sh), never a hand edit of the JSONL; insights.jsonl has only a read "
                "script (insights-read.sh), so state the correction in a new note. NEVER pop/remove: "
                "union-by-id merge has no tombstone (guard-1072)")
    if surface == "meta_logs":
        return ("append-only log: never edit or pop a row (guard-1072); a correction is a new row, "
                "or a tree or convention note that supersedes it and names the row")
    if surface == "published_pages":
        return ("edit in place and republish the page; a page someone else owns is reported to them, "
                "not swept (rb-100889)")
    if surface.startswith("agent_files"):
        return ("correct through the script that owns the file (wm-*.sh for working memory); "
                "a hand-kept YAML file is edited in place")
    if surface == "world_team_state":
        return "correct through team-state-update.sh, never a hand edit"
    if surface == "world_readings":
        return "qualify in place with a dated CORRECTED line: a reading records what was measured then"
    if surface == "evolution_streams":
        return "append-only history: nothing to edit; the row shows what was believed when it was written"
    return "edit-in-place"


# One source for the product-repo text surface (). A glob list is a hidden premise:
# it once omitted .tsx/.jsx/.mjs/.cjs/.sh, so a claim falsified there was never read while the
# coverage table still counted the surface as scanned. The coverage table now prints these.
PRODUCT_REPO_GLOBS = ["**/*.md", "**/*.java", "**/*.py", "**/*.ts", "**/*.tsx", "**/*.js",
                      "**/*.jsx", "**/*.mjs", "**/*.cjs", "**/*.lua", "**/*.sh"]


# ------------------------------------------------------------ the registry ----

@dataclass(frozen=True)
class Surface:
    """One row of what the sweep reads (). root names the store it sits in and at the
    directory under that root its globs are relative to. An "agent" row is built once per agent
    directory, with "{agent}" in its name filled in. A missing root reads UNREADABLE; globs that match
    nothing under a root that exists read as an informative empty zero."""
    name: str
    root: str                  # project | world | meta | agent | pages | product
    globs: tuple = ()
    at: str = ""
    kind: str = "text"         # text | tree_index | board | jsonl | rows
    unit: str = "files"
    fields: tuple = ()         # jsonl: the record fields read
    nested: str = ""           # jsonl: the sub-record list flattened (goals inside aspirations)
    goal_fields: bool = False  # jsonl: read precondition descriptions, count unread narrative fields
    skip: tuple = ()           # first path parts another row reads (or that carry no claim)
    left_out: tuple = ()       # rows: file names left out and counted, never silently
    needs: tuple = ()          # agent rows: built only when one of these files exists
    evidence: bool = False     # append-only history: its hits are EVIDENCE, never edit targets


@dataclass(frozen=True)
class Exclusion:
    """What no row reads, by name, with the reason. root: core/scripts | core/tests | world | meta | agent."""
    root: str
    names: tuple
    reason: str


def _globs(prefix, *exts):
    return tuple(f"{prefix}**/*.{ext}" for ext in exts)


_GOAL_ROW = dict(kind="jsonl", unit="records", fields=tuple(_GOAL_FIELDS), nested="goals", goal_fields=True)

REGISTRY = (
    Surface("knowledge_tree", "world", ("**/*.md",), at="knowledge/tree"),
    # 2026-11-30: the index summaries in _tree.yaml are the copy retrieval serves first
    # (guard-3886, rb-7465), and the md glob above never reads them; a superseded claim in one
    # summary stood through two sweeps and was found by a hand grep only.
    Surface("tree_index", "world", ("_tree.yaml",), at="knowledge/tree", kind="tree_index", unit="summaries"),
    # Beliefs, outcomes, transitions, patterns and strategies sit beside the tree and state claims.
    Surface("world_knowledge", "world", ("*.yaml", "*.md", "patterns/**/*.md", "patterns/**/*.yaml",
                                         "strategies/**/*.md", "strategies/**/*.yaml"), at="knowledge"),
    Surface("world_conventions", "world",
            _globs("", "md", "yaml", "yml", "json", "txt", "py", "pddl", "soln"), at="conventions"),
    Surface("core_conventions", "project", ("*.md",), at="core/config/conventions"),
    Surface("framework_config", "project", ("*.md", "*.yaml", "*.json", "*.jsonl", "*.txt"), at="core/config"),
    # : core/config has sub-directories (rationale, modes, handlers, templates) that no
    # other row reads. A new one is read at once; conventions/ has its own row and is not read twice.
    Surface("framework_config_dirs", "project",
            _globs("*/", "md", "yaml", "yml", "json", "jsonl", "txt", "sh", "py"), at="core/config",
            skip=("conventions",)),
    Surface("framework_rules", "project", ("*.md",), at=".claude/rules"),
    Surface("skills", "project", ("*/SKILL.md",), at=".claude/skills"),
    Surface("framework_scripts", "project", ("*.py", "*.sh", "*.md"), at="core/scripts"),
    # Test comments and fixtures, gates, checks and audit helpers assert claims too.
    Surface("framework_script_dirs", "project",
            _globs("*/", "py", "sh", "cjs", "json", "jsonl", "md", "yaml", "txt"), at="core/scripts"),
    Surface("core_tests", "project", _globs("tests/", "py", "sh", "json", "md", "yaml", "txt"), at="core"),
    # : the daemon source (endpoints, world handlers, their tests).
    Surface("mind_api", "project", ("src/**/*.py", "tests/**/*.py"), at="mind_api"),
    # : the domain scripts were read only when a caller passed --product-repo.
    Surface("world_scripts", "world",
            _globs("", "py", "sh", "md", "cjs", "js", "mjs", "ps1", "lua", "json", "yaml", "yml"), at="scripts"),
    # : a superseded wording stood in the Program, inside none of the other world rows.
    Surface("world_program", "world", ("program.md",)),
    # The world's living top-level files (forged skills, module health, sources, team state, the
    # verification checklist) and its docs, config, readings, team-state shards and test data.
    Surface("world_files", "world", ("*.md", "*.yaml", "*.yml", "*.json"), skip=("program.md",)),
    Surface("world_docs", "world", _globs("docs/", "md", "yaml", "py", "txt", "json", "jsonl")
            + _globs("learning-plan/", "md", "yaml")),
    Surface("world_config", "world", _globs("config/", "yaml", "yml", "md", "txt", "json", "jsonl")),
    Surface("world_readings", "world", _globs("readings/", "md", "jsonl", "json", "yaml", "txt")),
    Surface("world_team_state", "world", ("team-state/**/*.yaml",)),
    Surface("world_tests", "world", _globs("tests/", "json", "jsonl", "py", "sh", "md", "yaml")),
    # : a falsified plan stood in a node AND in a coordination post (rb-102296).
    Surface("board", "world", ("*.jsonl",), at="board", kind="board", unit="posts"),
    Surface("reasoning_bank", "world", ("reasoning-bank.jsonl",), kind="jsonl", unit="records",
            fields=("title", "content", "when_to_use", "failure_lesson")),
    Surface("guardrails", "world", ("guardrails.jsonl",), kind="jsonl", unit="records",
            fields=("rule", "trigger_condition", "action_hint")),
    # Goals are NESTED inside aspiration records: flatten, or the surface scans the wrappers only.
    Surface("goals", "world", ("aspirations.jsonl",), **_GOAL_ROW),
    Surface("hypotheses", "world", ("pipeline.jsonl",), kind="rows", unit="records"),
    Surface("pattern_signatures", "world", ("pattern-signatures.jsonl",), kind="rows", unit="records"),
    Surface("world_records", "world", ("journal.jsonl", "grants.jsonl", "tree-debt.jsonl",
                                       "unit-economics.jsonl"), kind="rows", unit="records"),
    Surface("evolution_streams", "world", ("*-evolution.jsonl", "reflection-history.jsonl"),
            kind="rows", unit="records", evidence=True),
    # EVERY agent's queue, not just the bound one (scoping to MIND_AGENT hid 4 of 5 live queues).
    Surface("goals_agent_{agent}", "agent", ("aspirations.jsonl",), needs=("aspirations.jsonl",), **_GOAL_ROW),
    # : a Self states the agent's purpose in the fleet's own vocabulary.
    Surface("self_agent_{agent}", "agent", ("self.md",), needs=("self.md",)),
    # : notes, and the JSONL rows that index them (retrieval serves those summaries). The
    # roster is every agent directory holding a Self OR an experience index.
    Surface("agent_notes_{agent}", "agent", ("experience/**/*.md", "journal/**/*.md"),
            needs=("self.md", "experience.jsonl")),
    Surface("agent_records_{agent}", "agent", AGENT_RECORD_FILES, kind="rows", unit="records",
            needs=("self.md", "experience.jsonl")),
    # Each agent's config and state files, and the session YAML a next session reads.
    Surface("agent_files_{agent}", "agent", ("*.yaml", "*.yml", "*.json", f"{SESSION_DIRNAME}/*.yaml",
                                             f"{SESSIONS_DIRNAME}/*/*.yaml")),
    # : the meta store's text files and logs hold beliefs in their own words.
    Surface("meta_files", "meta", ("**/*.yaml", "**/*.yml", "**/*.md", "**/*.txt", "**/*.json",
                                   "*/**/*.jsonl")),
    Surface("meta_logs", "meta", ("*.jsonl",), kind="rows", unit="records",
            left_out=(META_LOG_EXCLUDE_PREFIX + "*",)),
    # Read only when a caller names them (see NOT SCANNED).
    Surface("published_pages", "pages", ("**/*.html", "**/*.md", "**/*.txt", "**/*.json")),
    Surface("product_repo", "product", tuple(PRODUCT_REPO_GLOBS)),
)

_HISTORY = "superseded or retired copies kept by design: what was believed, never something to correct"
_RESIDUE = "markers, locks, backups and other scratch residue"
# A child of a censused root that no row reads and no rule here names is UNREGISTERED: the run names
# it and the verdict is never CLEAN. Adding a store means adding a row, or a rule with its reason.
EXCLUSIONS = (
    Exclusion("core/scripts", ("__pycache__", ".pytest_cache", ".mypy_cache", ".python-shim"),
              "bytecode, tool caches and the generated per-machine launcher shim"),
    Exclusion("core/scripts", ("*.orig", "*.rej", "*.swp", "*~", "*.bak*", "*.tmp"), _RESIDUE),
    Exclusion("core/tests", ("__pycache__", ".pytest_cache"), "bytecode and tool caches"),
    Exclusion("world", (".history",), _HISTORY),
    Exclusion("world", ("audit-reports",),
              "evidence folders: records of what was measured, never corrected in place; search one by hand"),
    Exclusion("world", ("telemetry", "skill-ledgers", "presence"),
              "event, skill-invocation and presence telemetry"),
    Exclusion("world", ("body-carriers", "body-diaries", "body-staged-wm"),
              "worker merge staging, consumed by the reducer"),
    Exclusion("world", ("*-archive.jsonl", "changelog*"), "closed, retired and rotated records: history"),
    Exclusion("world", ("deletions.jsonl", "notifications-sent.jsonl"),
              "ledgers of deletions and sent mail (mail holds addresses; correct a sent message with a new one)"),
    Exclusion("world", ("*-metrics.jsonl", "*-overrides.jsonl", "*-ledger.jsonl", "*-log.jsonl",
                        "*-refusals.jsonl", "*-samples.jsonl", "*-anomalies.jsonl", "*-detections.jsonl",
                        "*-mismatches.jsonl", "*-extractions.jsonl", "*-carries.jsonl",
                        "*-corrections.jsonl", "*-edits.jsonl", "*-trend.jsonl", "*-use.jsonl",
                        "*-retired.jsonl", "*-utilization.jsonl", "retrieval-trace*.jsonl",
                        "productivity-snapshots*.jsonl", "audit-*.jsonl"),
              "append-only telemetry, counters and decision ledgers: events, not beliefs"),
    Exclusion("world", (".initialized", "*.lock", "*.tmp", "*_tmp*", "*.bak*", "*-backup*",
                        "*.stackdump", "*.err", "*.last-flush"), _RESIDUE),
    Exclusion("meta", (".history",), _HISTORY),
    Exclusion("meta", (META_LOG_EXCLUDE_PREFIX + "*",),
              "gate-firing telemetry: one row per firing, free text only in an override reason"),
    Exclusion("meta", (".initialized", "*.lock", "*.last-flush", "*.done", "*.bak*", "*-backup*"), _RESIDUE),
    Exclusion("agent", ("program-alignment-features.jsonl",),
              "training data (item 517): alignment verdicts with what they were judged against, events, not beliefs"),
    Exclusion("agent", ("temp",), "the staging queue drained into durable stores (temp-store.md), never a store"),
    Exclusion("agent", ("retrieval-utility-features.jsonl",),
              "training data (item 514): verdicts with their inputs copied in, events, not beliefs"),
    Exclusion("agent", (SESSION_DIRNAME, SESSIONS_DIRNAME),
              "machine-local session state; only its YAML (working memory, handoff, questions) carries claims"),
    Exclusion("agent", (".history", "archive", "aspirations-archive.jsonl",
                        "capture-evictions-archive.jsonl", "changelog.jsonl"), _HISTORY),
    Exclusion("agent", ("curator-gate-features.jsonl",),
              "training data (item 516): insight scores with the insights they were given to, events, not beliefs"),
    Exclusion("agent", ("health", "logs", ".experience-stats", "candidate-grooming-ledger.jsonl",
                        "candidate-grooming-features.jsonl",
                        "curriculum-promotions.jsonl", "execution-diary.jsonl", "skill-invocations.jsonl",
                        "skill-reloads.jsonl"), "telemetry and ledgers: events, not beliefs"),
    Exclusion("agent", ("BACKLOG.md", "COMPLETION-REPORT.md"),
              "reports their skill regenerates: correct the source they were built from"),
    Exclusion("agent", ("board-triage-features.jsonl",),
              "training data (item 515): dispositions with the posts they were given to, events, not beliefs"),
    Exclusion("agent", ("decision-rule-features.jsonl",),
              "training data (item 542): decision rules with the goal and node they came from, events, not beliefs"),
    Exclusion("agent", ("fresh-eyes-signal-features.jsonl",),
              "training data (item 556): fresh-eyes signal scores with the briefing they were read from, "
              "events, not beliefs"),
    Exclusion("agent", ("fresh-eyes-code-features.jsonl",),
              "training data (item 587): fresh-eyes-code findings with the files they were reviewed in, "
              "events, not beliefs"),
    Exclusion("agent", ("local-paths.conf", ".initialized", "*.lock", "*.bak*", "*-backup*", "*.tmp"),
              "path settings, markers and residue"),
)

# Why the unread part of a child that a row does read is left unread, keyed (exclusion root, child).
PARTIAL_NOTES = {
    ("world", "knowledge"): "knowledge/archive (retired nodes and receipts: history) and derived caches",
    ("world", "conventions"): "backups and the change log beside the conventions",
    ("world", "scripts"): "logs, run outputs and backups beside the scripts",
    ("world", "board"): "reads files are receipts, not posts",
    ("agent", "experience"): "non-.md files beside the notes are command output and scratch kept as evidence",
    ("agent", SESSION_DIRNAME): "session state other than its top-level YAML files (baselines, staged merges)",
    ("agent", SESSIONS_DIRNAME): "session state other than YAML",
}


def _agent_dirs():
    try:
        from _paths import agents_root  # type: ignore
        return sorted(p for p in agents_root().iterdir() if p.is_dir() and not p.name.startswith("."))
    except Exception:
        return []


def _built(bases, agents):
    """(name, row, base, label_root) for every surface this run builds from REGISTRY."""
    for row in REGISTRY:
        if row.root == "agent":
            for d in agents:
                if not row.needs or any((d / n).is_file() for n in row.needs):
                    yield row.name.format(agent=d.name), row, d, PROJECT_ROOT
        elif row.root in bases:
            yield row.name, row, bases[row.root], bases[row.root]


def _board_files(board):
    """(post files, other files) of the board: every channel file, daily shard and archive. The reads
    files are receipts of who read a channel, not posts."""
    entries = sorted(p for p in board.iterdir() if p.is_file()) if board.is_dir() else []
    posts = [p for p in entries if p.suffix == ".jsonl" and not p.name.endswith(BOARD_READS_SUFFIXES)]
    return posts, [p for p in entries if p not in posts]


def _row_files(row, root, limit=None):
    """(files, truncated, left_out): what one row reads under its root."""
    if row.kind == "board":
        try:
            posts, other = _board_files(root)
        except OSError:  # _board_surface reports the unreadable root
            posts, other = [], []
        return posts, False, other
    if row.kind in ("jsonl", "tree_index"):
        path = root / row.globs[0]
        return ([path] if path.is_file() else []), False, []
    files, truncated = _iter_text_files(root, row.globs, limit=limit if row.kind == "text" else None,
                                        skip=row.skip)
    left = [p for p in files if any(fnmatch.fnmatchcase(p.name, g) for g in row.left_out)]
    return [p for p in files if p not in left], truncated, left


def _planned_files(bases, agents=()):
    """Every file the rows would read, listed without reading one (the census needs no content)."""
    planned = set()
    for _name, row, base, _label in _built(bases, agents):
        files, _truncated, _left = _row_files(row, base / row.at if row.at else base)
        planned.update(str(p) for p in files)
    return planned


def _walk_files(root):
    """Every regular file under a directory, nested __pycache__ aside. scandir: no stat per entry."""
    stack = [os.fspath(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name != "__pycache__":
                            stack.append(entry.path)
                    elif entry.is_file():
                        yield entry.path
        except OSError:
            continue


def _census_roots(bases, agents):
    """(label, exclusion root, path) of every root whose children the census accounts for."""
    return ([("core/scripts", "core/scripts", bases["project"] / "core" / "scripts"),
             ("core/tests", "core/tests", bases["project"] / "core" / "tests"),
             ("world", "world", bases["world"]), ("meta", "meta", bases["meta"])]
            + [(f"{d.parent.name}/{d.name}", "agent", d) for d in agents])


def census(roots, read):
    """The children of each root that no row reads, whole or in part, with their file counts. read is
    the set of files some row read. A child no row reads and no exclusion names is UNREGISTERED."""
    out = []
    for label, kind, root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir(), key=lambda p: p.name):
            files = list(_walk_files(child)) if child.is_dir() else [str(child)]
            unread = [f for f in files if f not in read]
            if not unread:
                continue
            entry = {"surface": f"{label}/{child.name}" + ("/" if child.is_dir() else ""),
                     "files": len(unread), "of": len(files), "bytes": sum(_size(f) for f in unread)}
            if len(unread) < len(files):
                entry["status"] = "partly_read"
                entry["reason"] = PARTIAL_NOTES.get((kind, child.name), "no row's globs match them")
            else:
                rule = next((r for r in EXCLUSIONS if r.root == kind
                             and any(fnmatch.fnmatchcase(child.name, g) for g in r.names)), None)
                entry["status"] = "excluded" if rule else "UNREGISTERED"
                entry["reason"] = rule.reason if rule else "no row reads it and no exclusion names it"
            out.append(entry)
    return out


def _precondition_texts(rec):
    """: the narrative text of a goal's verification.preconditions.

    The field carries two forms side by side (goal-schemas.md): a STRING (an LLM-evaluated
    condition) and a DICT with `type` + `description` (a selector-evaluated predicate). The
    2026-11-23 relay measured a falsified claim standing in pc-374-2476-ask-answer's
    `description` while the sweep printed CLEAN — the dict form is where the live plan text
    lives, so it is read here; the string form too. Anything else in a precondition
    (command, after_ref, ids) is machine plumbing, not narrative."""
    ver = rec.get("verification")
    if not isinstance(ver, dict):
        return []
    out = []
    for pc in (ver.get("preconditions") or []):
        if isinstance(pc, str):
            if pc.strip():
                out.append(pc.strip())
        elif isinstance(pc, dict):
            desc = pc.get("description")
            if isinstance(desc, str) and desc.strip():
                out.append(desc.strip())
    return out


def _regions(text, tokens, min_tokens, radius):
    """[(verdict, why, matched, line_no, line, span)], one per merged region where tokens cluster.

    The retraction marker is searched over the SAME span the tokens were counted over
    (g-115-13645): a marker inside a later merged hit's window used to be invisible.
    """
    lines = text.splitlines()
    return [(*classify("\n".join(lines[span[0] - 1:span[1]]), matched, tokens, min_tokens),
             matched, ln, line, span)
            for ln, _window, matched, line, span in _merge_adjacent(_windows(text, tokens, radius))]


def _size(path):
    try:
        return os.stat(path).st_size
    except OSError:
        return 0


def _record_id(row, lineno):
    """The name a row goes by in a hit: its id, a journal row's file, else its line number."""
    if isinstance(row, dict):
        for key in ("id", "journal_file"):
            if isinstance(row.get(key), str) and row[key]:
                return row[key]
    return f"L{lineno}"


def _string_leaves(value, out, depth=0):
    """Append every string VALUE inside a JSON value, nested lists and dicts included. Keys are
    names, not claims. Rows from the experience, journal and log stores have no common shape
    (guard-2597), so no field list is assumed."""
    if depth > 40:
        return
    if isinstance(value, str):
        if value.strip():
            out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _string_leaves(item, out, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _string_leaves(item, out, depth + 1)


def _leaves_text(row):
    out = []
    _string_leaves(row, out)
    return "\n".join(out) or None


def _board_text(row):
    """What a post says: subject, text and body (the 12 directive rows of the coordination archive
    carry subject and body and no text), then its tags. Author, channel and type are metadata."""
    if not isinstance(row, dict):
        return None
    parts = [row[k] for k in ("subject", "text", "body") if isinstance(row.get(k), str) and row[k].strip()]
    if not parts:
        return None
    tags = row.get("tags")
    if isinstance(tags, list) and any(isinstance(t, str) for t in tags):
        parts.append(" ".join(t for t in tags if isinstance(t, str)))
    return "\n".join(parts)


def _judge_whole(text, tokens, min_tokens):
    """(verdict, why, matched, text) judging a record as ONE unit, as the reasoning-bank and goal
    surfaces do; None when no token appears. Whitespace is folded first, so a phrase a line break
    splits inside one field still matches."""
    low = " ".join(text.lower().split())
    matched = sorted({t for t in tokens if " ".join(t.lower().split()) in low})
    if not matched:
        return None
    verdict, why = classify(text, matched, tokens, min_tokens)
    return verdict, why, matched, text


def _rows_surface(name, files, tokens, judge, text_of, excluded=(), on_row=None, unit="records"):
    """Scan JSONL files row by row: the big stores cannot be held as a list (: the board is
    250,000 posts in 308 MB).

    text_of(row) is what a row says (None = it says nothing); judge(text) returns (verdict, why,
    matched, shown) or None when no token appears in it. Every line is counted. A line that does not
    parse is read RAW and flagged, never dropped: a torn or corrupt line must not vanish (guard-2179;
    on a store being appended to, one torn last line is a transient read, so re-run before filing).
    A row that only shares words with the claim is counted, not listed (coverage unrelated_unlisted):
    listing them would drown the work-list, and the figure keeps the total honest (guard-2529). Files
    left out by name are counted and named in the coverage, with their bytes.
    """
    extra = {"files": 0, "unparsed": 0, "no_text_rows": 0, "unrelated_unlisted": 0,
             "excluded_files": len(excluded), "excluded_names": sorted(p.name for p in excluded),
             "excluded_bytes": sum(_size(p) for p in excluded)}
    rec = {"scanned": 0, "unit": unit, "hits": [], "error": None, "extra": extra}
    unreadable = []
    for p in files:
        try:
            with p.open(encoding="utf-8", errors="replace") as fh:
                extra["files"] += 1
                for lineno, raw in enumerate(fh, 1):
                    raw = raw.strip()
                    if not raw:
                        continue
                    rec["scanned"] += 1
                    try:
                        row, unparsed = json.loads(raw), False
                    except Exception:
                        row, unparsed = None, True
                        extra["unparsed"] += 1
                    if on_row is not None and isinstance(row, dict):
                        on_row(row, lineno)
                    text = raw if unparsed else text_of(row)
                    if text is None:
                        extra["no_text_rows"] += 1
                        continue
                    judged = judge(text)
                    if judged is None:
                        continue
                    verdict, why, matched, shown = judged
                    if verdict == "UNRELATED":
                        extra["unrelated_unlisted"] += 1
                        continue
                    rid = f"L{lineno}" if unparsed else _record_id(row, lineno)
                    hit = {"surface": name, "path": f"{p.name}#{rid}", "record_id": rid,
                           "line": lineno, "verdict": verdict, "why": why, "matched_tokens": matched,
                           "excerpt": _excerpt(shown, matched), "correction_shape": correction_shape(name)}
                    if unparsed:
                        hit["unparsed"] = True
                    elif isinstance(row, dict):
                        for key, alt in (("author", "posted_by"), ("timestamp", "posted_at")):
                            val = row.get(key) or row.get(alt)
                            if isinstance(val, str):
                                hit[key] = val
                    rec["hits"].append(hit)
        except OSError as exc:
            unreadable.append(f"{p.name}: {exc}")
    if unreadable:
        extra["unreadable_files"] = unreadable
        rec["error"] = f"{len(unreadable)} file(s) unreadable: " + "; ".join(unreadable[:3])
    return rec


def _board_surface(board, tokens, min_tokens, radius):
    """The message board: every post of every channel file, daily shard and archive ().

    A post is immutable, so a post that asserts a falsified claim is corrected by a LATER reply that
    names it (reply_to) and carries a retraction marker; this reads that reply as the correction. A
    reply that names the post in its text only, with no reply_to, is NOT linked, which errs toward
    ASSERTS, the safe side. A long post is judged by the lines around the claim, not by one word in
    it: stale is in the fleet's everyday vocabulary and sits in many long posts.
    """
    if not board.is_dir():
        return {"scanned": 0, "unit": "posts", "hits": [], "error": f"root missing: {board}"}
    try:
        posts, excluded = _board_files(board)
    except OSError as exc:
        return {"scanned": 0, "unit": "posts", "hits": [], "error": f"unreadable: {board} ({exc})"}
    replies, seen = {}, {"lo": None, "hi": None}

    def on_row(row, lineno):
        ts = row.get("timestamp") or row.get("posted_at")
        if isinstance(ts, str) and ts:
            seen["lo"] = ts if seen["lo"] is None else min(seen["lo"], ts)
            seen["hi"] = ts if seen["hi"] is None else max(seen["hi"], ts)
        target = row.get("reply_to")
        if isinstance(target, str) and target:
            text = _board_text(row)
            if text and RETRACTION_MARKERS.search(text):
                replies.setdefault(target, str(row.get("id") or f"L{lineno}"))

    def judge(text):
        regions = _regions(text, tokens, min_tokens, radius)
        if not regions:
            return None
        speaking = [r for r in regions if r[0] != "UNRELATED"]
        verdict, why, matched, _ln, line, _span = (speaking or regions)[-1]
        return verdict, why, matched, line

    rec = _rows_surface("board", posts, tokens, judge, _board_text, excluded, on_row, unit="posts")
    for hit in rec["hits"]:
        reply = replies.get(hit["record_id"])
        if reply and hit["verdict"] == "ASSERTS":
            hit["verdict"] = "ALREADY_CORRECTED"
            hit["why"] = (f"post {reply} replies to this one (reply_to) and carries a retraction marker: "
                          "a board post is never edited, so the reply is the correction. Read it to "
                          "confirm it is about this claim")
    rec["extra"].update(earliest=seen["lo"], latest=seen["hi"])
    return rec


def _text_surface(name, root, files, truncated, globs, label_root, tokens, min_tokens, radius, read):
    rec = {"scanned": len(files), "unit": "files", "hits": [], "error": None,
           "truncated": truncated, "patterns": list(globs)}
    if not root.exists():
        # Only a MISSING root is vacuous. A root that exists and holds
        # nothing is an informative zero.
        rec["error"] = f"root missing: {root}"
    for p in files:
        txt = _read(p)
        if txt is None:
            continue
        read.add(str(p))
        for verdict, why, matched, ln, line, span in _regions(txt, tokens, min_tokens, radius):
            rec["hits"].append({
                "surface": name,
                "path": str(p.relative_to(label_root)) if str(p).startswith(str(label_root)) else str(p),
                "line": ln,
                "verdict": verdict,
                "why": why,
                "matched_tokens": matched,
                "excerpt": _excerpt(line, matched),
                "span_lines": f"{span[0]}-{span[1]}",
                "correction_shape": correction_shape(name),
            })
    return rec


def _tree_index_surface(index, tokens, min_tokens, read):
    """The tree index's summaries, one unit per node key. Parsed, not line-scanned: the index wraps
    each summary across lines, which splits multi-word tokens. The index exists wherever a tree does,
    so a missing or unparseable index is a failed path (UNREADABLE), never an informative zero."""
    rec = {"scanned": 0, "unit": "summaries", "hits": [], "error": None}
    try:
        import yaml  # only this surface needs it
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        nodes = (yaml.load(index.read_text(encoding="utf-8"), Loader=loader) or {}).get("nodes") or {}
    except FileNotFoundError:
        rec["error"], nodes = f"index missing: {index}", {}
    except Exception as exc:
        rec["error"], nodes = f"index unreadable: {exc}", {}
    if not rec["error"] and not (isinstance(nodes, dict) and nodes):
        # Every real index carries a nodes mapping: an empty, null, absent or non-mapping
        # one measured nothing, so it is a failed read too, never a clean zero.
        rec["error"] = f"index has no nodes mapping: {index}"
    if not rec["error"]:
        read.add(str(index))
    for key, node in (nodes.items() if isinstance(nodes, dict) else ()):
        summary = str(node.get("summary") or "") if isinstance(node, dict) else ""
        if not summary:
            continue
        rec["scanned"] += 1
        low = summary.lower()
        matched = sorted({t for t in tokens if t.lower() in low})
        if not matched:
            continue
        verdict, why = classify(summary, matched, tokens, min_tokens)
        rec["hits"].append({
            "surface": "tree_index", "path": f"{index.name}#{key}", "record_id": key,
            "line": None, "verdict": verdict, "why": why, "matched_tokens": matched,
            "excerpt": _excerpt(summary, matched), "correction_shape": correction_shape("tree_index"),
        })
    return rec


def _jsonl_surface(name, path, row, tokens, min_tokens, read):
    """Scan a JSONL store record by record, judging the row's fields. row.nested flattens sub-records
    (goals inside aspirations): without it the goal surface scans only the aspiration wrappers and
    silently misses every goal inside them. row.goal_fields (goal surfaces) also reads every
    precondition description and counts, per record, the NAMED-UNREAD narrative fields that carry
    content, so the coverage table names what the sweep left unread (g-115-15932, guard-3489)."""
    fields = list(row.fields)
    records, err = _jsonl_records(path)
    if row.nested:
        flat = []
        for r in records:
            for sub in (r.get(row.nested) or []):
                if isinstance(sub, dict):
                    flat.append(sub)
        records = flat
    rec = {"scanned": len(records), "unit": "records", "hits": [], "error": err}
    unread_counts = {}
    extra_fields = {"verification.preconditions": _precondition_texts} if row.goal_fields else {}
    for r in records:
        blob = "\n".join(str(r.get(f, "")) for f in fields
                         if r.get(f) and f not in _APPEND_ORDERED_FIELDS)
        units = [blob] if blob else []
        for f in fields:
            if f in _APPEND_ORDERED_FIELDS and r.get(f):
                units.extend(b.strip() for b in _APPEND_MARKER_LINE.split(str(r[f])) if b.strip())
        for dotted, getter in extra_fields.items():
            for text in getter(r):
                if text:
                    units.append(text)
        if row.goal_fields:
            for uf in _GOAL_FIELDS_UNREAD:
                if uf == "verification.preconditions":
                    # read as of  — never counted unread
                    continue
                if uf.startswith("verification."):
                    val = (r.get("verification") or {}).get(uf.split(".", 1)[1])
                else:
                    val = r.get(uf)
                if val:
                    unread_counts[uf] = unread_counts.get(uf, 0) + 1
        if not units:
            continue
        judged = []
        for unit in units:
            low = unit.lower()
            matched = sorted({t for t in tokens if t.lower() in low})
            if matched:
                judged.append((classify(unit, matched, tokens, min_tokens), matched, unit))
        if not judged:
            continue
        # The latest unit that speaks to the claim decides; UNRELATED speaks to nothing.
        speaking = [j for j in judged if j[0][0] != "UNRELATED"]
        (verdict, why), matched, deciding = (speaking or judged)[-1]
        #  (2026-12-19): a record's excerpt was always its title or rule, so a hit that
        # matched in its body showed none of the words that made it one, with no line to go by
        # (35 of 78 ASSERTS on these stores). It is the stretch of the DECIDING unit that shows the
        # matched words, as on every other surface (_excerpt, ); the title or rule
        # stays when it shows as many of them.
        head = (r.get("title") or r.get("rule") or blob)[:240]
        window = _excerpt(" ".join(deciding.split()), matched)
        n_head, n_window = (sum(t.lower() in s.lower() for t in matched) for s in (head, window))
        rec["hits"].append({
            "surface": name,
            "path": f"{path.name}#{r.get('id') or r.get('goal_id') or '?'}",
            "record_id": r.get("id") or r.get("goal_id"),
            "line": None,
            "verdict": verdict,
            "why": why,
            "matched_tokens": matched,
            "excerpt": head if n_head >= n_window else window,
            "correction_shape": correction_shape(name),
        })
    if row.goal_fields:
        rec["fields_read"] = sorted(_GOAL_FIELDS_READ)
        rec["fields_unread"] = list(_GOAL_FIELDS_UNREAD)
        rec["unread_field_counts"] = unread_counts
    if not rec["error"]:
        read.add(str(path))
    return rec


# ---------------------------------------------------------------- the run ----

def sweep(tokens, min_tokens=2, radius=2, product_repo=None, per_surface_limit=DEFAULT_LIMIT,
          pages_dir=None):
    bases = {"project": PROJECT_ROOT, "world": WORLD_DIR, "meta": META_DIR}
    # Published pages and a product repo sit outside every store: read only when a caller names them.
    if pages_dir:
        bases["pages"] = Path(pages_dir)
    if product_repo:
        bases["product"] = Path(product_repo)
    agents = _agent_dirs()
    surfaces, read = {}, set()

    def judge_whole(text):
        return _judge_whole(text, tokens, min_tokens)

    for name, row, base, label_root in _built(bases, agents):
        root = base / row.at if row.at else base
        files, truncated, left = _row_files(row, root, limit=per_surface_limit)
        if row.kind == "text":
            rec = _text_surface(name, root, files, truncated, row.globs, label_root,
                                tokens, min_tokens, radius, read)
        elif row.kind == "tree_index":
            rec = _tree_index_surface(root / row.globs[0], tokens, min_tokens, read)
        elif row.kind == "board":
            rec = _board_surface(root, tokens, min_tokens, radius)
            read.update(str(p) for p in files)
        elif row.kind == "jsonl":
            rec = _jsonl_surface(name, root / row.globs[0], row, tokens, min_tokens, read)
        elif root.is_dir():
            rec = _rows_surface(name, files, tokens, judge_whole, _leaves_text, excluded=left)
            read.update(str(p) for p in files)
        else:
            rec = {"scanned": 0, "unit": row.unit, "hits": [], "error": f"root missing: {root}"}
        if row.evidence:
            # History: nothing there is edited, so a hit is evidence, never an edit target.
            rec["evidence"] = True
            for hit in rec["hits"]:
                if hit["verdict"] == "ASSERTS":
                    hit["verdict"] = "EVIDENCE"
        surfaces[name] = rec

    not_scanned = []
    if not pages_dir:
        not_scanned.append({"surface": "published_pages",
                            "how": "pass --pages-dir DIR (the saved bodies of the account's published "
                                   "pages: list them, save each, state listed versus saved; rb-100889)"})
    if not product_repo:
        not_scanned.append({"surface": "product_repo",
                            "how": "pass --product-repo PATH (source docblocks and docs outside every "
                                   "governed store)"})
    # No row reads these two: a message is never amended and a PR body lives on the remote. Both show
    # what was believed, so the run names them with the command that reads them.
    greps = " ".join(f"--grep={shlex.quote(t)}" for t in tokens)
    not_scanned.append({"surface": "commit_messages",
                        "how": f"git log --all -i -F {greps} --format='%h %as %s' (evidence: a message is "
                               "never amended; a later commit or a note corrects it)"})
    not_scanned.append({"surface": "pr_bodies",
                        "how": "gh pr list --state all --search '\"TOKEN\" in:body' --json number,title,url "
                               "(once per token, in each repository the claim touches; evidence: correct "
                               "a merged PR with a comment)"})
    unread = census(_census_roots(bases, agents), read)
    not_scanned.extend(unread)
    unregistered = [e["surface"] for e in unread if e["status"] == "UNREGISTERED"]

    all_hits = [h for s in surfaces.values() for h in s["hits"]]
    asserts = [h for h in all_hits if h["verdict"] == "ASSERTS"]
    # A zero is vacuous ONLY when the path failed. A surface whose root exists
    # and legitimately holds nothing scanned zero and told you something true —
    # conflating the two makes every sparse deployment look broken and trains
    # readers to ignore the warning that matters (rb-245 protects the FIRST case).
    # ... or when a file of the surface could not be read: a lane that read part of its files must
    # not report coverage it did not have.
    unreadable = [n for n, s in surfaces.items()
                  if (s["scanned"] == 0 and s["error"]) or s.get("extra", {}).get("unreadable_files")]
    # Rows that only share words with the claim are COUNTED, not listed (a 250,000-row board would
    # drown the list); the totals must still add up.
    unlisted = sum(s.get("extra", {}).get("unrelated_unlisted", 0) for s in surfaces.values())
    empty = [n for n, s in surfaces.items() if s["scanned"] == 0 and not s["error"]]

    truncated = [n for n, s in surfaces.items() if s.get("truncated")]

    # : goal surfaces carry named-UNREAD narrative fields. When a scanned
    # record holds content in one, a CLEAN verdict would be a vacuous zero for that
    # field (the rb-245 / guard-1102 class this tool exists to prevent) — so the
    # coverage carries the counts and the verdict answers INCOMPLETE_FIELDS instead.
    goal_surfaces = [n for n, s in surfaces.items() if "unread_field_counts" in s]
    incomplete_fields = {
        n: surfaces[n]["unread_field_counts"] for n in goal_surfaces
        if surfaces[n]["unread_field_counts"]
    }

    return {
        "tokens": tokens,
        "min_tokens_to_assert": min_tokens,
        "surfaces_scanned": len(surfaces),
        "coverage": {n: {"scanned": s["scanned"], "unit": s["unit"], "error": s["error"],
                         "truncated": s.get("truncated", False),
                         "evidence": s.get("evidence", False),
                         "patterns": s.get("patterns"),
                         "fields_read": s.get("fields_read"),
                         "fields_unread": s.get("fields_unread"),
                         "unread_field_counts": s.get("unread_field_counts"),
                         **s.get("extra", {})}
                     for n, s in surfaces.items()},
        "truncated_surfaces": truncated,
        "unreadable_surfaces": unreadable,
        "empty_surfaces": empty,
        "not_scanned_surfaces": not_scanned,
        "unregistered_children": unregistered,
        "goal_surfaces_with_unread_fields": sorted(incomplete_fields),
        "counts": {
            "total_hits": len(all_hits) + unlisted,
            "ASSERTS": len(asserts),
            "ALREADY_CORRECTED": sum(1 for h in all_hits if h["verdict"] == "ALREADY_CORRECTED"),
            "UNRELATED": sum(1 for h in all_hits if h["verdict"] == "UNRELATED") + unlisted,
            "EVIDENCE": sum(1 for h in all_hits if h["verdict"] == "EVIDENCE"),
        },
        "verdict": (
            "UNREADABLE_SURFACES" if unreadable else
            "TRUNCATED_SURFACES" if truncated else
            "CORRECTIONS_REQUIRED" if asserts else
            "INCOMPLETE_FIELDS" if incomplete_fields else
            "UNREGISTERED_STORES" if unregistered else
            "CLEAN"
        ),
        "asserts": sorted(asserts, key=lambda h: (h["surface"], h["path"], h["line"] or 0)),
        "all_hits": all_hits,
    }


def _same_words(path):
    """The paths a reviewer classified same-words in Step 4, one per line, as
    `surface:path` or a bare path. Blank lines and lines starting with # are
    skipped; a # inside a line is kept, since record paths carry one
    (reasoning-bank.jsonl#rb-001)."""
    out = set()
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.add(ln)
    return out


def compare_rerun(baseline, current, same_words=frozenset()):
    """Step 6, mechanised: every artifact the first run found ASSERTS must have
    moved, to ALREADY_CORRECTED or out of the hits entirely, unless the reviewer
    classified it same-words in Step 4. Keyed by (surface, path), because a
    correction shifts line numbers; a file is residual while ANY hit in it still
    reads ASSERTS, which errs toward a second look."""
    def by_path(res, verdict=None):
        keys = {}
        for h in res.get("all_hits") or res.get("asserts") or []:
            if verdict and h.get("verdict") != verdict:
                continue
            keys.setdefault((h.get("surface"), h.get("path")), set()).add(h.get("verdict"))
        return keys
    before = by_path(baseline, "ASSERTS")
    now = by_path(current)
    moved, residual = [], []
    for key in sorted(before, key=lambda k: (str(k[0]), str(k[1]))):
        verdicts = now.get(key, set())
        row = {"surface": key[0], "path": key[1]}
        if "ASSERTS" in verdicts:
            row["same_words"] = f"{key[0]}:{key[1]}" in same_words or key[1] in same_words
            residual.append(row)
        else:
            row["now"] = "ALREADY_CORRECTED" if "ALREADY_CORRECTED" in verdicts else "no hit"
            moved.append(row)
    new = [{"surface": k[0], "path": k[1]} for k, v in sorted(now.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1])))
           if "ASSERTS" in v and k not in before]
    unexpected = [r for r in residual if not r["same_words"]]
    return {"moved": moved, "residual": residual, "new_asserts": new,
            "registered": not unexpected and not new}


def _coverage_note(cov):
    """The row-surface figures a reader needs beside the scanned count (guard-2529: what a surface
    excluded or did not list is a figure of its own, never a silent subtraction)."""
    bits = [f"{k}={cov[k]}" for k in ("files", "unparsed", "no_text_rows", "unrelated_unlisted")
            if k in cov]
    if cov.get("excluded_files"):
        names = cov.get("excluded_names") or []
        shown = ", ".join(names[:3]) + (f", +{len(names) - 3} more" if len(names) > 3 else "")
        bits.append(f"excluded={cov['excluded_files']} files {cov.get('excluded_bytes', 0)} B ({shown})")
    if cov.get("earliest"):
        bits.append(f"posts {str(cov['earliest'])[:10]}..{str(cov.get('latest') or '')[:10]}")
    return (" " + " ".join(bits)) if bits else ""


def _family(surface):
    """A dated or numbered series shares one name: retrieval-trace-2026-12-01.jsonl and its siblings."""
    return re.sub(r"\.\d+$", ".N", re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", surface))


def _print_not_scanned(entries):
    """The NOT SCANNED block: the surfaces a flag or a command reaches, then every unread child."""
    print("  NOT SCANNED this run (a CLEAN verdict does not cover them):")
    for e in entries:
        if "how" in e:
            print(f"    {e['surface']}: {e['how']}")
    by_reason = {}
    for e in entries:
        if e.get("status") == "excluded":
            by_reason.setdefault(e["reason"], {}).setdefault(_family(e["surface"]), []).append(e)
    for reason, families in by_reason.items():
        members = [e for group in families.values() for e in group]
        names = ", ".join(f"{name} ({sum(e['files'] for e in group)})" for name, group in families.items())
        print(f"    excluded, {reason} — {sum(e['files'] for e in members)} file(s), "
              f"{sum(e['bytes'] for e in members)} B: {names}")
    for e in entries:
        if e.get("status") == "partly_read":
            print(f"    partly read: {e['surface']} {e['files']} of {e['of']} files unread, "
                  f"{e['bytes']} B ({e['reason']})")
    for e in entries:
        if e.get("status") == "UNREGISTERED":
            print(f"    UNREGISTERED: {e['surface']} {e['files']} file(s) — add a registry row or an exclusion")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tokens", required=True,
                    help="Comma-separated distinctive tokens of the falsified claim.")
    ap.add_argument("--claim", default="", help="One-line statement of the falsified claim (echoed).")
    ap.add_argument("--min-tokens", type=int, default=2,
                    help="Distinct tokens that must co-occur for ASSERTS (default 2).")
    ap.add_argument("--radius", type=int, default=2, help="Context lines each side (default 2).")
    ap.add_argument("--product-repo", default=None, help="Optional product repo root to also scan.")
    ap.add_argument("--pages-dir", default=None,
                    help="Optional directory of SAVED published-page bodies (*.html, *.md, *.txt, "
                         "*.json) to also scan. The sweep cannot list a service's pages: list them, "
                         "save each, and state the listed and saved counts (rb-100889).")
    ap.add_argument("--output", choices=["json", "text"], default="text")
    ap.add_argument("--show", type=int, default=25, help="Max ASSERTS rows in text output.")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                    help=f"Max files scanned per text surface (default {DEFAULT_LIMIT}). A surface "
                         "that hits this is reported TRUNCATED — coverage is incomplete.")
    ap.add_argument("--save", default=None,
                    help="Also write the JSON result to this file: the first run's baseline.")
    ap.add_argument("--baseline", default=None,
                    help="A --save file from the first run: compare this re-run with it (Step 6).")
    ap.add_argument("--same-words", default=None,
                    help="With --baseline: file of the hits classified same-words in Step 4, "
                         "one `surface:path` or path per line; those may stay ASSERTS.")
    args = ap.parse_args()

    tokens = [t.strip() for t in args.tokens.split(",") if t.strip()]
    if not tokens:
        print(json.dumps({"error": "no tokens supplied"}))
        return 2

    res = sweep(tokens, min_tokens=args.min_tokens, radius=args.radius,
                product_repo=args.product_repo, per_surface_limit=args.limit,
                pages_dir=args.pages_dir)
    res["claim"] = args.claim
    if args.baseline:
        try:
            base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
            sw = _same_words(args.same_words) if args.same_words else frozenset()
        except (OSError, ValueError) as e:
            print(json.dumps({"error": f"--baseline/--same-words unreadable: {e}"}))
            return 2
        res["rerun"] = compare_rerun(base, res, sw)
    if args.save:
        Path(args.save).write_text(json.dumps(res, indent=1), encoding="utf-8")

    if args.output == "json":
        print(json.dumps(res, indent=1))
    else:
        print(f"claim-artifact-sweep  tokens={tokens}  min_tokens={args.min_tokens}")
        if args.claim:
            print(f"  falsified claim: {args.claim}")
        print(f"  VERDICT: {res['verdict']}")
        c = res["counts"]
        print(f"  hits: {c['total_hits']}  ASSERTS={c['ASSERTS']} "
              f"ALREADY_CORRECTED={c['ALREADY_CORRECTED']} UNRELATED={c['UNRELATED']} "
              f"EVIDENCE={c['EVIDENCE']}")
        print("  coverage (positive control — a 0 here is UNREADABLE, not clean):")
        for n, cov in res["coverage"].items():
            if cov["scanned"] == 0:
                flag = "  <-- UNREADABLE (vacuous zero)" if cov["error"] \
                    else "  <-- empty (root present, nothing to scan)"
            elif cov.get("truncated"):
                flag = "  <-- TRUNCATED at cap: coverage INCOMPLETE, raise --limit"
            elif cov.get("unreadable_files"):
                flag = "  <-- UNREADABLE (a file of this surface could not be read)"
            else:
                flag = ""
            if cov.get("evidence"):
                flag += "  (history: hits are EVIDENCE)"
            err = f" err={cov['error']}" if cov["error"] else ""
            pats = f" globs={' '.join(cov['patterns'])}" if cov.get("patterns") else ""
            # : a goal surface names the fields it read AND the narrative
            # fields it does not, with the per-field counts of scanned records that
            # carry content — a CLEAN that never read a field is a vacuous zero (rb-245).
            fields_note = ""
            if cov.get("fields_read"):
                fields_note = f" fields_read={','.join(cov['fields_read'])}"
                if cov.get("fields_unread"):
                    ufc = cov.get("unread_field_counts") or {}
                    detail = ", ".join(f"{f}={ufc[f]}" for f in cov["fields_unread"] if ufc.get(f))
                    fields_note += f" fields_UNREAD={','.join(cov['fields_unread'])}"
                    if detail:
                        fields_note += f" (records holding content: {detail})"
            print(f"    {n:<24} {cov['scanned']:>6} {cov['unit']}{err}{flag}{pats}{fields_note}"
                  f"{_coverage_note(cov)}")
        if res["not_scanned_surfaces"]:
            _print_not_scanned(res["not_scanned_surfaces"])
        if res["goal_surfaces_with_unread_fields"] and res["verdict"] != "CLEAN":
            print(f"  NOTE: goal surface(s) {', '.join(res['goal_surfaces_with_unread_fields'])} "
                  f"hold content in NAMED-UNREAD fields — the verdict above covers only "
                  f"fields_read; an unread field may still carry the claim")
        if res["asserts"]:
            print(f"  --- ASSERTS (correct ALL of these in ONE change, guard-1710) ---")
            for h in res["asserts"][:args.show]:
                loc = f":{h['line']}" if h["line"] else ""
                print(f"    [{h['surface']}] {h['path']}{loc}")
                print(f"       {h['excerpt']}")
                if h.get("span_lines"):
                    print(f"       tokens counted and marker searched over lines {h['span_lines']}")
                print(f"       why: {h['why']}")
                print(f"       fix: {h['correction_shape']}")
            if len(res["asserts"]) > args.show:
                print(f"    ... and {len(res['asserts']) - args.show} more (use --output json)")
        evidence = [h for h in res["all_hits"] if h["verdict"] == "EVIDENCE"]
        if evidence:
            print(f"  --- EVIDENCE ({len(evidence)}; append-only history, nothing to edit) ---")
            for h in evidence[:args.show]:
                print(f"    [{h['surface']}] {h['path']}")
        rr = res.get("rerun")
        if rr is not None:
            print(f"  RE-RUN vs baseline: {'REGISTERED' if rr['registered'] else 'NOT REGISTERED'}"
                  f"  moved={len(rr['moved'])} residual={len(rr['residual'])} new={len(rr['new_asserts'])}")
            for r in rr["residual"]:
                tag = "same-words (allowed)" if r["same_words"] else "STILL ASSERTS"
                print(f"    {tag}: [{r['surface']}] {r['path']}")
            for r in rr["new_asserts"]:
                print(f"    NEW ASSERTS: [{r['surface']}] {r['path']}")
    rc = {"UNREADABLE_SURFACES": 3, "TRUNCATED_SURFACES": 4}.get(res["verdict"], 0)
    if rc == 0 and res.get("rerun") is not None and not res["rerun"]["registered"]:
        rc = 5
    return rc


if __name__ == "__main__":
    sys.exit(main())
