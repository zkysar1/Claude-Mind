#!/usr/bin/env python3
"""Detect active guardrails that forbid a command an always-run protocol line invokes.

THE CLASS (g-115-4005, generalised from ZDS g-001-253). Guardrails and SKILL.md
protocol text have asymmetric reach: an always-run protocol line is executed every
iteration by every agent, while a guardrail is read only when retrieval happens to
surface it. When the two disagree the protocol wins silently, the guardrail becomes
decorative while still reading `active`, and the store shows a healthy rule whose
behaviour is the opposite of what it says.

WHY THE OBVIOUS PREDICATE DOES NOT WORK -- measured on this corpus 2026-08-01
(alpha), NOT assumed. The originating spec proposed: extract command tokens
from guardrail rules, grep SKILL.md for the same token, report co-occurrence, on the
argument that "the false-positive cost is one human/LLM read". Measured against 1,969
active guardrails and 93 SKILL.md files:

    naive script-name co-occurrence .................... 1,137 rows
    + require a prohibition word anywhere in the rule ... 1,137 rows  (-3.6%)
    + require script+FLAG rather than bare script .........  443 rows
    + require the SKILL.md line be unconditional ..........  311 rows
    + require the prohibition to GOVERN the command .......   12 rows

The prohibition-word filter is worth almost nothing because "before" and "never" are
the native idiom of guardrail prose -- they are in the rules for reasons unrelated to
the command named. And the deeper inversion: guardrails overwhelmingly PRESCRIBE the
correct invocation rather than prohibit it (`guard-1036` teaches the right
`board-post.sh --channel` form; nine guardrails teach correct `iteration-close.sh
--phase` usage). Co-occurrence therefore points the WRONG WAY -- it scores evidence
that a command is being used correctly as evidence it is forbidden. See rb-6305.

WHAT ACTUALLY DISCRIMINATES, and why each part earns its place:
  1. The prohibition must GOVERN the command -- same sentence, marker positioned
     before it. This is the single biggest lever (311 -> 12).
  2. The signature must carry at least one flag, and extends to the following
     literal argument. `guard-531` forbids `tree-update.sh --set <key> last_updated`,
     NOT `--set` generally; matching on the flag alone reports every `--set
     growth_state` call in the framework.
  3. Compliance narration is RANKED, NOT DROPPED. A SKILL.md line citing the guard
     id, or negating the call ("No explicit ... call needed"), is usually the
     protocol OBEYING the guardrail. But suppressing those rows outright would hide
     a genuine violation that happens to cite its own guardrail, so they are
     reported last with `likely_compliance: true`. A filter that silently drops the
     true case is the failure mode this whole check exists to prevent.
  4. A REMEDY the rule prescribes is compliance too, and narration cannot see it.
     Point 3 keys on what the call site SAYS; a line that simply DOES the
     prescribed thing says nothing, so narration can never rescue it. When a
     guardrail's prohibition and its sanctioned alternative share one sentence
     ("do not line-grep: use tree-find-node.sh --text"), point 1 indexes the
     REMEDY as though it were the forbidden thing and every obedient call site is
     reported as violating the rule it is following. `prescribed_signatures`
     re-reads such a signature as compliance, but ONLY when EVERY owner prescribes
     it -- one owner prescribing while another forbids is a real conflict and the
     row stays actionable. Rows carry `compliance_reason` (narrated|prescribed).
     Measured on the live corpus 2026-09-20 (echo, g-115-7411), one run,
     two scans over the same corpus: hits 150 -> 150 (nothing dropped),
     actionable 137 -> 109; guard-6732 supplied 28 of those 137 and goes to 0.
     guard-3572's 35 rows are UNCHANGED and are a DIFFERENT defect -- its
     signature truncates at an uppercase placeholder (`--channel X`) and then
     matches every board-read call site. Do not conflate the two.

Read-only. Exit 0 always unless --exit-on-hits is passed (then 1 when unreviewed
conflicts remain), so it is safe to wire into an advisory sweep.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# A command signature: script name followed by at least one flag, plus any
# literal (non-placeholder) argument tokens that follow. Placeholders like
# <key> are captured but normalised away -- they carry no matching power.
INVOCATION_RE = re.compile(
    r"\b([A-Za-z0-9_][A-Za-z0-9_.-]*\.(?:py|sh))"
    r"((?:\s+(?:--[a-z][a-z0-9-]*|<[^>]{1,40}>|[a-z][a-z0-9_.-]*))+)"
)

# Prohibition markers. Case-insensitive is load-bearing: guardrail prose opens
# sentences with "Never ..." and a case-sensitive matcher silently misses every
# one of them. A positive control caught exactly that bug during development.
PROHIBITION_RE = re.compile(
    r"\b(never|do\s+not|don'?t|must\s+not|refuse\s+to\s+run|forbid\w*|"
    r"prohibit\w*|not\s+be\s+run|avoid)\b",
    re.I,
)

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.;!?])\s+|\n")

# Lines that are the protocol OBEYING the guardrail rather than violating it.
COMPLIANCE_RE = re.compile(
    r"(no\s+explicit|not\s+needed|no\s+longer|do\s+NOT\s+add|never\s+use|"
    r"guard-\d+|auto-fires|is\s+NOT\s+needed|MUST\s+NOT)",
    re.I,
)

# A guardrail whose REMEDY is itself a command. The prohibition and its
# sanctioned alternative routinely share one sentence ("do not line-grep: use
# tree-find-node.sh --text"), so constrained_signatures indexes the REMEDY as
# though it were the forbidden thing, and every call site that obeys the rule
# is then reported as violating it. COMPLIANCE_RE cannot rescue those rows: it
# keys on NARRATION, and a line that simply DOES the prescribed thing narrates
# nothing. Scale: guard-6732 alone owned 28 actionable rows -- 21% of the 133
# zeta parsed across three cycles / three agents / three boxes (
# progress_note), and 20% of the 137 measured here 2026-09-20 (echo).
# Two counts of the same defect at two moments, not a disagreement; the
# docstring's point 4 carries today's before/after.
#
# The marker must appear BETWEEN the prohibition marker and the invocation, or
# "NEVER use foo.sh --bar" would read as a prescription — which is why a bare
# `use` is NOT a member. Every member here is a CONTRASTIVE connective: it can
# only introduce an alternative to something already forbidden.
#
# Every token is \b-anchored (guard-3845). Unanchored, `sanctioned\s+alternative`
# also matches "UNsanctioned alternative", which means the opposite -- and this
# regex's false-positive direction is the SILENT one: a wrongly-matched
# prescription reclassifies a genuine conflict as compliance. Deliberately NOT
# inflected (`prefer`, not `prefer(s|red)`): under-matching leaves a row
# actionable, which is the recoverable error, and widening the prescription set
# is the direction that needs its own corpus delta (guard-2201, guard-3351).
PRESCRIPTION_RE = re.compile(
    r"(\binstead\b|\brather\s+than\b|\bin\s+place\s+of\b|\bprefer\b|"
    r"\bsanctioned\s+alternative\b|\bthe\s+remedy\s+is\b|:\s*use\b|"
    r"\buse\s+(?:the\s+)?\S+\s+instead\b)",
    re.I,
)

# An explicit, author-supplied reconciliation escape hatch (per the goal spec):
# a guardrail carrying `reconciled: <reason>` is a known-and-accepted pairing.
RECONCILED_RE = re.compile(r"\breconciled:\s*(\S.*)", re.I)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _world_path() -> Path:
    """Resolve world/ through the framework resolver, not a hardcoded guess.

    world/ is an EXTERNAL, per-agent-configured path (see
    core/config/conventions/external-paths.md) -- a `PROJECT_ROOT/.mind-data`
    literal happens to be right on this box and is wrong on any deployment
    that configures it elsewhere. _paths.WORLD_DIR is the single source of
    truth. Env override stays first so tests can point at a tmp corpus.
    """
    env = os.environ.get("WORLD_PATH") or os.environ.get("WORLD_DIR")
    if env:
        return Path(env)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _paths import WORLD_DIR  # type: ignore

        if WORLD_DIR:
            return Path(WORLD_DIR)
    except Exception:
        pass
    return _project_root() / ".mind-data" / "world"


def load_guardrails(world: Path) -> list[dict]:
    path = world / "guardrails.jsonl"
    rows: list[dict] = []
    if not path.exists():
        return rows
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows


# Where a command signature ends and prose resumes. Guardrail rules embed
# invocations mid-sentence ("... --set <key> last_updated after an Edit"), so
# without a boundary the trailing English is captured as arguments and the
# signature never matches a real SKILL.md line. Found by the test suite: two
# synthetic rules ending in prose extracted junk tuples while the live corpus
# happened not to, which is exactly the case a hand-check would miss.
_PROSE_STOP = frozenset("""
a an the and or but for that this these those it its to in on of as at by per via
from into with without after before when while if then so because which is are be
was were do does did not no use uses using run runs call calls calling should must
you your we our they their there here how why what who
""".split())


def normalise_args(raw: str) -> tuple[str, ...]:
    """Flags and literal arguments, truncated where prose resumes.

    Placeholder tokens (<key>) are dropped but do NOT terminate the sequence --
    `--set <key> last_updated` must still yield ('--set', 'last_updated').
    """
    out: list[str] = []
    for tok in raw.split():
        if tok.startswith("<"):
            continue
        if not tok.startswith("--") and tok.lower().strip(".,;:'\"") in _PROSE_STOP:
            break
        out.append(tok.strip(".,;:'\""))
    return tuple(t for t in out if t)


def constrained_signatures(rule: str) -> set[tuple[str, tuple[str, ...]]]:
    """Command signatures a prohibition GOVERNS in this rule text.

    Governed means: same sentence as a prohibition marker, and positioned
    after it. A signature must contain at least one flag -- without that,
    prose following a script name ("_env.sh must add the ...") is captured
    as if it were an argument list.
    """
    found: set[tuple[str, tuple[str, ...]]] = set()
    for sentence in SENTENCE_SPLIT_RE.split(rule or ""):
        marker = PROHIBITION_RE.search(sentence)
        if not marker:
            continue
        for match in INVOCATION_RE.finditer(sentence):
            if match.start() < marker.start():
                continue  # the command precedes the prohibition -- not governed
            args = normalise_args(match.group(2))
            if not any(a.startswith("--") for a in args):
                continue  # no flag -> prose, not a command signature
            found.add((match.group(1), args))
    return found


def prescribed_signatures(rule: str) -> set[tuple[str, tuple[str, ...]]]:
    """Command signatures this rule PRESCRIBES as the remedy, not forbids.

    Same sentence scope as constrained_signatures, and deliberately a SUBSET of
    it: only a signature that is already "governed" (after a prohibition marker)
    can be re-read as the remedy, because that is the shape that mis-indexes.
    The discriminator is a CONTRASTIVE connective sitting between the
    prohibition marker and the invocation -- "do not line-grep: use
    tree-find-node.sh --text". A signature with no prohibition marker before it
    was never indexed, so it needs no rescue here.
    """
    found: set[tuple[str, tuple[str, ...]]] = set()
    for sentence in SENTENCE_SPLIT_RE.split(rule or ""):
        marker = PROHIBITION_RE.search(sentence)
        if not marker:
            continue
        for match in INVOCATION_RE.finditer(sentence):
            if match.start() < marker.start():
                continue
            gap = sentence[marker.end():match.start()]
            if not PRESCRIPTION_RE.search(gap):
                continue  # no contrastive connective -- the command is forbidden
            args = normalise_args(match.group(2))
            if not any(a.startswith("--") for a in args):
                continue
            found.add((match.group(1), args))
    return found


def build_index(guardrails: list[dict]) -> dict:
    """(script, args) -> {"owners": [...], "reconciled": {...}, "prescribed_by": [...]}"""
    index: dict = {}
    for g in guardrails:
        if (g.get("status") or "active") != "active":
            continue
        rule = g.get("rule") or ""
        gid = g.get("id")
        rec = RECONCILED_RE.search(rule)
        prescribed = prescribed_signatures(rule)
        for sig in constrained_signatures(rule):
            entry = index.setdefault(
                sig, {"owners": [], "reconciled": {}, "prescribed_by": []}
            )
            entry["owners"].append(gid)
            if rec:
                entry["reconciled"][gid] = rec.group(1)[:200]
            if sig in prescribed:
                entry["prescribed_by"].append(gid)
    return index


def line_matches(line: str, script: str, args: tuple[str, ...]) -> bool:
    if script not in line:
        return False
    for tok in args:
        if not re.search(r"(?<![\w-])" + re.escape(tok) + r"(?![\w-])", line):
            return False
    return True


# A core/config path as a SKILL.md names it, placeholders (<id>, {name}) included.
LOADED_REF_RE = re.compile(r"core/config/[A-Za-z0-9_.<>{}*/-]+")


def scan(root: Path, index: dict) -> list[dict]:
    hits: list[dict] = []
    # A skill's protocol is its SKILL.md, the other markdown in its own directory,
    # and the core/config markdown it loads on demand. The 2026-12-18 LLM-reduction
    # moves put many step bodies in digests and phase files a SKILL.md names, and
    # they run every time the skill does: reading SKILL.md alone lost 26 of this
    # corpus's hits to those moves (). Each file is scanned once, under
    # the first skill (sorted) that names it. conventions/ and rationale/ hold
    # reference text, not protocol, and a ref with a literal `*` is a prose glob,
    # not a file the skill loads.
    files: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for skill_md in sorted(root.glob(".claude/skills/*/SKILL.md")):
        try:
            text = skill_md.read_text(encoding="utf-8")
        except Exception:
            continue
        loaded: set[Path] = {p for p in skill_md.parent.glob("*.md") if p != skill_md}
        for m in LOADED_REF_RE.finditer(text):
            ref = m.group(0).rstrip(".,;:)`'\"")
            if "*" in ref or ref.startswith(("core/config/conventions/", "core/config/rationale/")):
                continue
            pat = re.sub(r"<[^>]*>|\{[^}]*\}", "*", ref)
            if pat.endswith("/") or (root / pat).is_dir():
                pat = pat.rstrip("/") + "/*.md"
            elif not pat.endswith(".md"):
                pat += "*.md"
            try:
                loaded.update(p for p in root.glob(pat) if p.is_file())
            except ValueError:  # a pattern pathlib refuses names no file to load
                continue
        for path in [skill_md] + sorted(loaded):
            if path not in seen:
                seen.add(path)
                files.append((skill_md.parent.name, path))
    for skill, path in files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for lineno, line in enumerate(lines, 1):
            # Compliance narration routinely spans a line break -- the negation
            # ("no explicit") lands on the previous comment line while the
            # command sits on this one. Measured on this corpus: a line-scoped
            # window mislabelled 2 of 6 actionable rows for exactly that reason.
            # Strip comment leaders before joining: prose in this corpus wraps
            # across comment lines, so "... — no" / "# explicit ... call needed"
            # puts the negation and its object on different lines with a `#`
            # between them. Joining raw would leave `no\n   # explicit`, which
            # no reasonable phrase regex matches.
            window = " ".join(
                re.sub(r"^\s*#+\s*", "", ln)
                for ln in lines[max(0, lineno - 3):lineno]
            )
            for (script, args), entry in index.items():
                if not line_matches(line, script, args):
                    continue
                # Two independent reasons a row is compliance, not conflict.
                # NARRATED: the call site says so in prose (the original
                # heuristic -- keep it, it catches cases the index cannot see).
                # PRESCRIBED: every guardrail that governs this signature names
                # it as the REMEDY, so obeying the rule IS running the command
                # and there is nothing for the call site to narrate. Require
                # ALL owners: if one rule prescribes the signature while
                # another forbids it, the row is a genuine conflict and must
                # stay actionable.
                # Evaluate each reason ONCE. Two calls to COMPLIANCE_RE -- one
                # for the flag, one for the reason -- would let the two fields
                # disagree the moment either call is edited alone.
                owners = entry["owners"]
                prescribed_by = entry.get("prescribed_by", [])
                narrated = bool(COMPLIANCE_RE.search(window))
                all_owners_prescribe = bool(owners) and set(prescribed_by) == set(owners)
                hits.append(
                    {
                        "skill": skill,
                        "file": path.relative_to(root).as_posix(),
                        "line": lineno,
                        "script": script,
                        "args": list(args),
                        "guardrails": owners,
                        "reconciled": entry["reconciled"],
                        "prescribed_by": prescribed_by,
                        "likely_compliance": narrated or all_owners_prescribe,
                        "compliance_reason": (
                            "narrated" if narrated
                            else "prescribed" if all_owners_prescribe
                            else None
                        ),
                        "text": line.strip()[:200],
                    }
                )
    # Real conflicts first; compliance narration last but never dropped.
    hits.sort(key=lambda h: (h["likely_compliance"], h["skill"], h["line"]))
    return hits


# ─────────────────── cadence gate (mirrors scar-tissue-check) ───────────────────
#
# WHY THIS SHAPE: this detector is SELF-ACTING (it measures and posts to the board
# itself), so per _cadence_registry.py it does NOT belong in the Phase 0.5e cadence
# battery — that battery is scoped to cadences whose fire-action is a single SKILL
# invocation. It gets its own precheck phase, exactly like scar-tissue-check and
# l1-skew-check. ()
#
# WHY A SEEN-SET: measured 2026-08-21 on the live corpus — active_guardrails=4318,
# actionable=58, novel=58, known_guardrails=[]. The detector carries no memory, so
# a cadence without dedup would re-report all 58 rows on every fire, which is the
# guard-1826 stateless-detector class (a hit is evidence the condition HOLDS, never
# that it is UNREPORTED) and trains readers to skip the instrument. The existing
# --known flag is the seam; the cadence path persists the seen set through it.

def _cadence_defaults() -> dict:
    return {"goal_cadence": 100, "wm_slot": "last_guardrail_conflict_check",
            "slate_cap": 10}


def _load_cadence_config() -> dict:
    """Load the ``guardrail_conflict_check`` block from aspirations.yaml."""
    cfg = _cadence_defaults()
    try:
        import yaml
        cfg_path = _project_root() / "core" / "config" / "aspirations.yaml"
        if not cfg_path.exists():
            return cfg
        with open(str(cfg_path), "r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
        block = loaded.get("guardrail_conflict_check") or {}
        cfg["goal_cadence"] = int(block.get("goal_cadence", cfg["goal_cadence"]))
        cfg["wm_slot"] = str(block.get("wm_slot", cfg["wm_slot"]))
        cfg["slate_cap"] = int(block.get("slate_cap", cfg["slate_cap"]))
    except Exception as e:
        print("[guardrail-protocol-conflict] cadence config read failed: " + str(e),
              file=sys.stderr)
    return cfg


def _count_completed_goals():
    """Total completed goals, via the shared _cadence_counter every cadence
    ritual uses (g-115-16455).

    Returns None when the count could NOT be read (timeout/rc!=0/OSError/parse)
    — callers treat None as FAILED MEASUREMENT. A real zero returns 0. The old
    shape returned 0 on EVERY failure path, which the zero-guard could only
    infer from a sentinel indistinguishable from empty."""
    from _cadence_counter import count_current, CadenceCountError
    try:
        return count_current()
    except CadenceCountError:
        return None


def _wm_read(slot):
    try:
        import _rt
        raw = (_rt.wm_read(slot=slot, as_json=True) or "").strip()
        if not raw or raw == "null":
            return None
        return json.loads(raw)
    except Exception:
        return None


def _wm_set(slot, value):
    """: the private subprocess shell-out to wm.py with timeout=10
    and a swallowed except is GONE. The stamp now goes through the shared
    daemon-backed writer (_wm_stamp.wm_set_checked), which reads the slot back
    and surfaces a lost stamp as a non-zero exit + an execution-diary line
    instead of one stderr line nobody reads (rb-922: silent fail-open
    exceptions in subprocess wrappers mask broken integrations). The cadence
    logic is not at fault and is unchanged."""
    from _wm_stamp import wm_set_checked
    wm_set_checked("guardrail-protocol-conflict", slot, value)


def _post_board(message: str) -> bool:
    """Post to the findings board. Message goes on STDIN — board-post.sh reads it
    there, not as an argv. Returns True on success; never raises (a board outage
    must not fail the detector, and the caller re-stamps only after this returns
    so a failed post simply re-fires next cadence)."""
    import subprocess
    try:
        # bash_cmd, never a bare "bash" argv: it resolves BASH (guard-580 — never
        # the System32 WSL stub) and passes the path as_posix (guard-581 —
        # str(WindowsPath) yields backslashes that bash strips as escapes).
        from _runtime_bash import bash_cmd
        script = _project_root() / "core" / "scripts" / "board-post.sh"
        result = subprocess.run(
            bash_cmd(script, "--channel", "findings", "--type", "finding",
                     "--tags", "guardrail-conflict,cadence,contradiction"),
            input=message, cwd=str(_project_root()),
            capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            print("[guardrail-protocol-conflict] board post failed: "
                  + (result.stderr or "")[:300], file=sys.stderr)
            return False
        return True
    except Exception as e:
        print("[guardrail-protocol-conflict] board post error: " + str(e),
              file=sys.stderr)
        return False


def _cadence_eval(current, last, cadence):
    """Classify the cadence from its three inputs; reads nothing, writes nothing.

    Returns (state, diff), state one of "due", "not_due", "failed_measurement"
    (diff < 0 on a zero count: the count failed, see _count_completed_goals) or
    "rebaseline" (diff < 0 on a real count: a stale watermark). _cadence_gate ACTS
    on the state (it re-stamps on rebaseline); --cadence-status only REPORTS it.
    """
    if not isinstance(last, dict):
        diff = min(current, cadence)
        return ("due" if diff >= cadence else "not_due"), diff
    last_count = int(last.get("goals_count_at_last_fire", 0) or 0)
    diff = current - last_count
    if last_count == 0:
        diff = min(diff, cadence)
    if diff < 0:
        return ("failed_measurement" if current == 0 else "rebaseline"), diff
    return ("due" if diff >= cadence else "not_due"), diff


def _cadence_gate():
    """Return (fire, current, cfg, last). fire=True when the cadence crossed.

    Carries the two load-bearing guards the sibling cadence scripts learned the
    hard way:

      first-fire normalization (g-001-190) — an unset slot must not fire on the
      full historical goal count; cap the diff at one cadence.

      zero-guard (guard-1091) — _count_completed_goals returns 0 as a SILENT
      FAILURE SENTINEL. Re-baselining on it would persist a transient failure as
      the new basis. Noop WITHOUT re-stamping so the next check retries.

      stale-watermark heal — a watermark ABOVE the live count pins diff negative
      forever, so --cadence exits 0 silently for good. Re-baseline (preserving
      the dedup seen-set) and noop. This file carried the other two guards but
      NOT this one until 2026-09-16: the two-level `if diff < 0:` / `if current
      == 0:` test of scar-tissue-check.py:489, l1-skew-check.py:455 and
      completed-not-closed-triage.py:636 had been flattened here into a single
      `and`, which silently dropped the else-branch that does the healing.
    """
    cfg = _load_cadence_config()
    current = _count_completed_goals()
    # FAILED MEASUREMENT (): None means the read failed (timeout/
    # rc/OSError/parse), NOT an empty store. Noop WITHOUT re-stamping so the
    # next check retries. The zero-guard/failed_measurement path below inferred
    # this from a 0 sentinel; the counter now signals failure directly.
    if current is None:
        print("[guardrail-protocol-conflict] completed-goal count FAILED to "
              "read (not a real zero) — noop WITHOUT re-stamp, retries next "
              "check", file=sys.stderr)
        return False, None, cfg, None
    last = _wm_read(cfg["wm_slot"])

    state, diff = _cadence_eval(current, last, cfg["goal_cadence"])
    if not isinstance(last, dict):
        return state == "due", current, cfg, None

    last_count = int(last.get("goals_count_at_last_fire", 0) or 0)
    if state == "failed_measurement":
        print(f"[guardrail-protocol-conflict] negative diff ({diff}) with "
              f"current=0 vs last={last_count} — FAILED MEASUREMENT, not a real "
              f"basis; noop WITHOUT re-stamp — retries next check", file=sys.stderr)
        return False, current, cfg, last
    if state == "rebaseline":
        # STALE-WATERMARK HEAL (/ lineage). Without this the
        # gate cannot distinguish "not due" from "never again": a watermark above
        # the live count makes diff permanently negative, so --cadence exits 0
        # SILENTLY forever and the goal that polls it keeps closing green while
        # the detector is dead. Measured 2026-09-16 (alpha): this slot held
        # 25927 against a live count of 14717 (three sibling slots read 14686 and a
        # fourth 14646, so the shared counter definition was fine) — diff -11210,
        # needing ~11310 more completed goals before it could fire again.
        # Re-stamp and do NOT fire: firing on a basis correction trades a starved
        # ritual for banner fatigue (guard-1090), and a re-baseline is not a fire,
        # so the last REAL timestamp is preserved.
        rebase = {
            "timestamp": last.get("timestamp", "0000-00-00T00:00:00"),
            "goals_count_at_last_fire": current,
            "rebaselined_from": last_count}
        # Preserve the dedup seen-set across a re-baseline. A count-basis
        # correction says nothing about WHICH conflicts were already disposed,
        # and dropping it would re-report every seen row on the next fire — the
        #  shape l1-skew-check records for its `shares` baseline.
        if isinstance(last.get("seen_guardrails"), list):
            rebase["seen_guardrails"] = last["seen_guardrails"]
        if last.get("novel_at_last_fire") is not None:
            rebase["novel_at_last_fire"] = last["novel_at_last_fire"]
        _wm_set(cfg["wm_slot"], rebase)
        print(f"[guardrail-protocol-conflict] negative diff ({diff}) — count basis "
              f"moved backward (last={last_count} > current={current}); re-baselined "
              f"to {current} — noop this iter")
        return False, current, cfg, last

    return state == "due", current, cfg, last


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--output", choices=["human", "json"], default="human")
    ap.add_argument("--world", default="", help="override WORLD_PATH (tests)")
    ap.add_argument("--root", default="", help="override project root (tests)")
    ap.add_argument(
        "--exit-on-hits",
        action="store_true",
        help="exit 1 when NEW (non-baselined) conflicts remain",
    )
    ap.add_argument(
        "--known",
        default="",
        help=(
            "comma-separated guardrail ids whose conflicts are already triaged. "
            "Rows owned entirely by known guardrails are still REPORTED but do "
            "not count as new. This is what makes --exit-on-hits mean 'a NEW "
            "guardrail contradicts a protocol line' (the goal's actual title) "
            "rather than 'the backlog is nonzero', which would be red forever "
            "and train readers to ignore it."
        ),
    )
    ap.add_argument(
        "--include-compliance",
        action="store_true",
        help="in human output, also print the likely-compliance rows",
    )
    ap.add_argument(
        "--cadence",
        action="store_true",
        help=(
            "cadence-gated periodic mode: exit 0 SILENTLY unless the completed-goal "
            "cadence has crossed. Also unions the persisted seen-set into --known so "
            "a repeat fire reports only NEW conflicts (without this the detector is "
            "stateless and re-reports its whole backlog every fire — guard-1826)."
        ),
    )
    ap.add_argument(
        "--cadence-status",
        action="store_true",
        help=(
            "print the cadence verdict as one JSON line and exit 0, writing nothing: "
            "no scan, no board post, no WM re-stamp. A stale watermark is REPORTED as "
            "state=rebaseline, not healed (only --cadence heals it). Takes precedence "
            "over every other mode. For a work-present gate on the polling goal."
        ),
    )
    ap.add_argument(
        "--post-board",
        action="store_true",
        help="post a findings-board message when novel conflicts exist",
    )
    args = ap.parse_args(argv)

    if args.cadence_status:
        cfg = _load_cadence_config()
        current = _count_completed_goals()
        # FAILED MEASUREMENT (): None means the read failed, not an
        # empty store. Report it explicitly rather than letting _cadence_eval
        # misread a None as a zero-basis diff.
        if current is None:
            print(json.dumps({
                "state": "failed_measurement",
                "due": False,
                "current": None,
                "last_count": None,
                "slot_set": False,
                "diff": None,
                "goal_cadence": cfg["goal_cadence"],
                "wm_slot": cfg["wm_slot"],
                "count_error": "completed-goal count could not be read (timeout/"
                               "rc/OSError/parse), not a real zero",
            }))
            return 0
        last = _wm_read(cfg["wm_slot"])
        state, diff = _cadence_eval(current, last, cfg["goal_cadence"])
        print(json.dumps({
            "state": state,
            "due": state == "due",
            "current": current,
            "last_count": (int(last.get("goals_count_at_last_fire", 0) or 0)
                           if isinstance(last, dict) else None),
            "slot_set": isinstance(last, dict),
            "diff": diff,
            "goal_cadence": cfg["goal_cadence"],
            "wm_slot": cfg["wm_slot"],
        }))
        return 0

    # Cadence gate FIRST — before any scanning work, so a noop costs one WM read
    # rather than a full 4k-guardrail x 93-file scan.
    cad_cfg, cad_current, cad_last = None, 0, None
    if args.cadence:
        fire, cad_current, cad_cfg, cad_last = _cadence_gate()
        if not fire:
            return 0

    world = Path(args.world) if args.world else _world_path()
    root = Path(args.root) if args.root else _project_root()

    guardrails = load_guardrails(world)
    index = build_index(guardrails)
    hits = scan(root, index)

    actionable = [
        h for h in hits if not h["likely_compliance"] and not h["reconciled"]
    ]
    known = {k.strip() for k in args.known.split(",") if k.strip()}
    # In cadence mode, fold the persisted seen-set into `known` so a repeat fire
    # reports only NEW conflicts. Measured 2026-08-21: without this, every fire
    # re-reports the full backlog (actionable=58, novel=58, known=[]) — the
    # guard-1826 stateless-detector class, which trains readers to skip the
    # instrument. Explicit --known still wins on top of it (a union, not an
    # override): an operator naming ids by hand must never be silently narrowed.
    if args.cadence and isinstance(cad_last, dict):
        known |= {str(g) for g in (cad_last.get("seen_guardrails") or [])}
    novel = [h for h in actionable if not set(h["guardrails"]) <= known]

    if args.output == "json":
        print(
            json.dumps(
                {
                    "active_guardrails": sum(
                        1 for g in guardrails if (g.get("status") or "active") == "active"
                    ),
                    "constrained_signatures": len(index),
                    "hits": len(hits),
                    "actionable": len(actionable),
                    "novel": len(novel),
                    "known_guardrails": sorted(known),
                    "rows": hits,
                }
            )
        )
    else:
        print(
            f"[guardrail-protocol-conflict] signatures={len(index)} "
            f"hits={len(hits)} actionable={len(actionable)} novel={len(novel)}"
        )
        for h in hits:
            if h["likely_compliance"] and not args.include_compliance:
                continue
            tag = " [likely compliance]" if h["likely_compliance"] else ""
            if h["reconciled"]:
                tag += f" [reconciled: {list(h['reconciled'])}]"
            print(
                f"  {h['file']}:{h['line']}{tag}\n"
                f"      {' '.join(h['guardrails'])} constrains "
                f"{h['script']} {' '.join(h['args'])}\n"
                f"      {h['text'][:130]}"
            )
        if not hits:
            print("  no conflicts detected")

    # ── cadence fire: post a BOUNDED slate, then re-stamp the seen-set ──
    if args.cadence and cad_cfg is not None:
        cap = int(cad_cfg.get("slate_cap", 10))
        # The rows this fire delivered. Without --post-board its own output listed
        # every row; with it, only the posted slate, and none when the post fails.
        delivered = novel
        if args.post_board and novel:
            # Quiet on a clean bill of health (no novel rows -> no post). An
            # instrument that posts on every fire trains its readers to skip it;
            # same posture scar-tissue-check takes.
            slate = novel[:cap]
            lines = [
                f"Guardrail/protocol conflict cadence: {len(novel)} NEW of "
                f"{len(actionable)} actionable ({len(hits)} raw hits over "
                f"{sum(1 for g in guardrails if (g.get('status') or 'active') == 'active')} "
                f"active guardrails).",
                f"Showing {len(slate)} of {len(novel)} (slate_cap={cap}) — "
                f"the cap bounds the SLATE, never the scan (guard-3830).",
                "",
                "Resolution class per guard-3814: find the PRECONDITION that makes "
                "each side right (scope-split). NEVER resolve by utilization counts "
                "or averaging. Output is a PROPOSAL — apply deliberately.",
                "",
            ]
            for h in slate:
                lines.append(
                    f"- {h['file']}:{h['line']} — {' '.join(h['guardrails'])} "
                    f"constrains {h['script']} {' '.join(h['args'])}"
                )
            delivered = slate if _post_board("\n".join(lines)) else []
        # Re-stamp AFTER the post, from the delivered rows only, so a row past the
        # cap or a failed post fires again next cadence ().
        seen = set(known)
        for h in delivered:
            seen |= {str(g) for g in h["guardrails"]}
        _wm_set(cad_cfg["wm_slot"], {
            "goals_count_at_last_fire": cad_current,
            "seen_guardrails": sorted(seen),
            "novel_at_last_fire": len(novel),
        })

    return 1 if (args.exit_on_hits and novel) else 0


if __name__ == "__main__":
    sys.exit(main())
