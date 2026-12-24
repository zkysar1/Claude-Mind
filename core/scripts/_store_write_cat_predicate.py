#!/usr/bin/env python3
"""Shared predicate for the store-write-cat enforcement triad -- THE SINGLE SOURCE OF TRUTH.

Refuse $(cat FILE) passed to a store-mutating wrapper unless the same command asserts FILE with test -s and a grep for one plain word (guard-2455)

Imported by BOTH store-write-cat-gate.py (Layer A, write-time) and store-write-cat-audit.py
(Layer C, detective). Do NOT inline this logic in either caller: the two layers
drifting apart is the specific defect this split prevents -- a gate and its
detective that disagree will each report the corpus clean for a different
half of it.

Filed under g-115-4790.
"""

from __future__ import annotations

import re

OVERRIDE_TOKEN = "STORE_WRITE_CAT_OVERRIDE"

# Wrappers that MUTATE durable or shared state and take a value argument. Derived ()
# from `ls core/scripts/*.sh` filtered on write verbs, then kept only where the script writes a
# store record, a board post, a goal field or the working memory. The family x verb product
# below follows the repo's naming convention for store wrappers, so one added later under that
# convention is covered at once; it also yields names with no script on disk today, which are
# inert (a command cannot invoke a script that is not there). Pure session-signal writers,
# the *-gate.sh hooks and the *-record.sh telemetry hooks are NOT here: a stale argument to
# them corrupts nothing shared. test_store_write_cat_gate pins that a core subset of these
# names exists on disk; it does not pin the product.
_STORE_FAMILIES = (
    "aspirations", "agent-aspirations", "pipeline", "experience", "guardrails",
    "reasoning-bank", "journal", "pattern-signatures", "spark-questions",
    "anticipated-failures",
)
_STORE_VERBS = (
    "add-goal", "add", "update-goal", "update-field", "update", "meta-update",
    "file-goalset", "set-status", "record-outcome", "append",
)
STORE_WRITE_WRAPPERS = frozenset(
    {f"{fam}-{verb}.sh" for fam in _STORE_FAMILIES for verb in _STORE_VERBS}
    | {
        "goal-field-append.sh", "goal-deferred-outcome-append.sh", "goal-precondition-set.sh",
        "board-post.sh",
        "peer-board-post.sh", "cross-world-post.sh", "meta-set.sh", "wm-set.sh",
        "wm-append.sh", "verified-wm-set.sh", "mind-append.sh", "mind-set.sh",
        "mind-write.sh", "store-field-append.sh", "tree-update.sh",
        "tree-add-child-node.sh", "decision-rules-append.sh", "evolution-log-append.sh",
        "meta-log-append.sh", "pending-questions-add.sh", "team-belief-write.sh",
        "team-state-update.sh", "experience-meta-update.sh", "category-registry.sh",
        # : the 11 free-text writers a two-direction census (2026-12-19) found
        # posting a value to a non-read daemon endpoint while unlisted. Each takes a
        # free-text or JSON body, so a stale-payload $(cat FILE) reaches shared state.
        # The six enum/ID writers the same census matched (experience-retire, pipeline-move,
        # spark-questions-increment, team-state-in-flight, tree-propagate,
        # tree-reconcile-capabilities) are deliberately NOT here: their payload is an enum
        # or a numeric, so a stale cat carries no free-text value. They are pinned with a
        # reason in test_store_write_cat_census.py so a future edit cannot drop them silently.
        "aspirations-complete-intent.sh", "experience-archive-goal.sh",
        "experience-update-fields.sh", "journal-merge.sh", "meta-dead-ends.sh",
        "meta-experiment.sh", "meta-transfer.sh", "skill-evaluate.sh",
        "skill-relations.sh", "strategy-apply.sh", "wm-drain-goals.sh",
    }
)

# $(cat FILE), $(<FILE), `cat FILE`, with an optional quoted path.
_SUBST = re.compile(
    r"(?:\$\(\s*(?:cat\s+(?:--\s+)?|<\s*)|`\s*cat\s+)"
    r"(?P<q>[\"']?)(?P<f>[^\s\"'`)]+)(?P=q)\s*[)`]"
)
_CLAUSE_SPLIT = re.compile(r"\n|;|&&|\|\||\|")
_WRAPPER = re.compile(r"(?:^|[\s/\"'])(?P<n>[A-Za-z0-9][A-Za-z0-9_.-]*\.sh)\b")

_FIX = (
    "Assert the payload file in THIS command before the write (guard-2455): "
    "`test -s FILE || exit 1` AND `grep -q WORD FILE || exit 1`, WORD being one word only THIS "
    "content has. Type it without quotes: letters, digits and hyphens only, never a phrase of the text, "
    "because words of a text do not belong in a command. "
    "test -s alone passes on any stale file; the grep is the load-bearing half. "
    "Name the file per goal (g-<id>-<purpose>.txt), never newdesc.txt, and read the record back "
    "afterwards for that word. Prefer --value-file or stdin where the wrapper has them. "
    "Override (a command that only QUOTES this shape): include " + OVERRIDE_TOKEN + "."
)


# One word of letters (of any language), digits and hyphens: nothing in it means anything to a shell.
_CHECK_WORD = re.compile(r"[^\W_](?:[^\W_]|-)*")


def _asserted(text: str, before: int, f: str) -> bool | None:
    """True when text[:before] holds BOTH a size test and a grep for a check word on exactly file f.
    None when both are there but a grep of f looks for more than a plain check word: a phrase of the
    text was typed into the command, where a quote mark in it would end the quotes."""
    head = text[:before]
    q = r"[\"']?"
    fe = re.escape(f)
    size = re.search(r"(?:\btest\s+(?:-s|-n)\s+|\[\[?\s+-s\s+)" + q + fe + q + r"(?![\w./-])", head)
    greps = re.findall(r"\bgrep\b[^\n;&|]*?" + q + fe + q + r"(?![\w./-])", head)
    if not (size and greps):
        return False
    words = [m.group("w") for m in re.finditer(
        r"\bgrep\s+(?:-[-\w]*\s+)*(?P<w>'[^'\n]*'|\"[^\"\n]*\"|[^\s'\"]+)\s+" + q + fe + q + r"(?![\w./-])", head)]
    plain = len(words) == len(greps) and all(_CHECK_WORD.fullmatch(re.sub(r"^(['\"])(.*)\1$", r"\2", w)) for w in words)
    return True if plain else None


def decide(payload_text: str) -> str | None:
    """Return a REASON to refuse, or None to allow.

    Refuse when one clause of the command passes $(cat FILE) / $(<FILE) to a wrapper in
    STORE_WRITE_WRAPPERS and the text BEFORE that clause lacks either half of the assertion
    on that same FILE: a `test -s` AND a `grep` of FILE (guard-2455), or when a grep of FILE looks
    for anything but one plain word. Same-command only:
    a PreToolUse gate has no cross-call state, so provenance across calls cannot be judged.
    Quoting the shape in a comment or a heredoc trips it too: the documented trade.
    """
    try:
        if not payload_text or "cat" not in payload_text and "$(<" not in payload_text:
            return None
        text = payload_text.replace("\\\n", " ")
        pos = 0
        for clause in _CLAUSE_SPLIT.split(text):
            start = text.find(clause, pos) if clause else pos
            pos = start + len(clause)
            if not clause:
                continue
            subs = list(_SUBST.finditer(clause))
            if not subs:
                continue
            wrappers = {m.group("n") for m in _WRAPPER.finditer(clause)} & STORE_WRITE_WRAPPERS
            if not wrappers:
                continue
            for m in subs:
                f = m.group("f")
                asserted = _asserted(text, start, f)
                if asserted is None:
                    return (
                        f"REFUSED: the grep that checks {f} before {sorted(wrappers)[0]} looks for more than "
                        "one plain word. A phrase of a text typed into a command can end its quotes, and the "
                        "shell runs what follows. " + _FIX
                    )
                if not asserted:
                    return (
                        f"REFUSED: $(cat {f}) is passed to {sorted(wrappers)[0]}, a wrapper that "
                        "writes shared state, with no assertion on that file earlier in this "
                        "command. If the producer of the file failed, cat reads a stale file and "
                        "the write lands with rc 0. " + _FIX
                    )
        return None
    except Exception:
        return None
