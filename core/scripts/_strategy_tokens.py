"""Shared tokenizer for the strategy-apply heuristic matcher.

One copy, imported by both matchers: the CLI twin `core/scripts/strategy-apply.py`
and the daemon's `mind_api/src/meta/strategy_apply.py`. They used to carry two
copies of `tokenize`; this module is now the only place the token pattern, the
stopword list and the goal-record tokenization live, so the two cannot drift.
`core/scripts/tests/test_strategy_tokens.py` pins that both import it and give
the same answer.

Two ways to build the keyword tokens a heuristic is matched against:

- `keyword_tokens(goal_keywords, goal_category)`: the caller's comma list plus
  the category, re-tokenized. Unchanged from before this module existed: no
  stopword filter, so a caller who passes `--goal-keywords` gets exactly the
  tokens it always got.
- `goal_tokens(goal)`: read off a goal record, so the model no longer picks the
  "significant tokens" by eye. Title, the first GOAL_DESCRIPTION_CHARS of the
  description, and category, tokenized, with STOPWORDS dropped. The filter
  matters because the match is any-overlap: a goal token like "the" would match
  every heuristic whose description contains it.

No I/O here. Each matcher reads the goal record its own way (the CLI from the
queue file, the daemon through its JSONL cache) and hands the parsed rows to
`find_goal`; likewise the parsed selection strategy to `custom_criteria`.
"""

from __future__ import annotations

import re

TOKEN_RE = re.compile(r"[a-z][a-z0-9-]{2,}")

# Same cut gate-d-inject's goal text uses (execute-protocol-digest Step 5e):
# long descriptions would otherwise outweigh the title.
GOAL_DESCRIPTION_CHARS = 500

# English function words of three letters or more (TOKEN_RE already drops
# shorter ones), plus "goal"/"goals", which almost every goal record and many
# heuristic descriptions contain. Applied to goal-record tokens only.
STOPWORDS = frozenset("""
about above after again against all also among and any are because been before
being below between both but can could did does doing done down during each else
etc ever few for from further get got had has have having her here him his how
into its itself just let like made make many may more most much must need needs
not now off once only onto other our out over own per put same say see shall she
should since some still such than that the their them themselves then there
therefore these they this those through thus too toward towards two under until
upon use used uses using very via was way were what when where whether which while
who whose why will with within without would yes yet you your yours
goal goals
""".split())


def tokenize(text):
    """Lower-cased tokens of three or more characters, starting with a letter."""
    return TOKEN_RE.findall((text or "").lower())


def keyword_match(heuristic, keyword_tokens):
    """True when any keyword token appears in the heuristic's description."""
    if not keyword_tokens:
        return False
    desc_tokens = set(tokenize(heuristic.get("description", "")))
    return any(kw in desc_tokens for kw in keyword_tokens)


def keyword_tokens(goal_keywords, goal_category):
    """Tokens from a comma-separated keyword list plus the category (no stopword filter)."""
    kw_raw = [k.strip() for k in str(goal_keywords or "").split(",") if k.strip()]
    if goal_category:
        kw_raw.append(goal_category)
    tokens = []
    for kw in kw_raw:
        tokens.extend(tokenize(kw))
    return list(dict.fromkeys(tokens))  # dedupe, preserve order


def goal_tokens(goal):
    """Tokens from a goal record's title, description head and category, stopwords dropped."""
    parts = [
        goal.get("title") or "",
        str(goal.get("description") or "")[:GOAL_DESCRIPTION_CHARS],
        goal.get("category") or "",
    ]
    tokens = [t for t in tokenize(" ".join(str(p) for p in parts)) if t not in STOPWORDS]
    return list(dict.fromkeys(tokens))


def match_tokens(goal_keywords, goal_category, goal=None):
    """The token list both matchers use: the keyword tokens, then the goal's, deduped."""
    tokens = keyword_tokens(goal_keywords, goal_category)
    if goal is not None:
        tokens.extend(goal_tokens(goal))
    return list(dict.fromkeys(tokens))


def find_goal(aspirations, goal_id):
    """The goal dict with `id == goal_id` in a parsed aspirations list, or None."""
    for asp in aspirations or []:
        if not isinstance(asp, dict):
            continue
        for g in asp.get("goals") or []:
            if isinstance(g, dict) and g.get("id") == goal_id:
                return g
    return None


def heuristic_row(heuristic, file, phase):
    """One heuristic as `--all` returns it: the match rows' keys, with the description uncut."""
    return {"id": heuristic.get("id"), "description": heuristic.get("description") or "",
            "file": file, "phase": phase, "times_applied": heuristic.get("times_applied", 0)}


def custom_criteria(selection_strategy):
    """goal-selection-strategy.yaml's custom_criteria list ([] when absent or not a list)."""
    cc = (selection_strategy or {}).get("custom_criteria")
    return cc if isinstance(cc, list) else []
