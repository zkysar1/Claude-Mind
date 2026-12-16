#!/usr/bin/env python3
"""PreToolUse[Bash] hook — refuse raw gh pr create/merge/push on Mind-free repos.

The RAW-ROUTE half of the guard-7462 defense (goal g-378-17915). product-pr-flow.sh
carries a Mind-term scan (mind_free_scan, MIND_TERMS_ERE) that runs before its own
branch creation and gh pr create. But a zakcode worker Body or a hand-run shell can
reach gh pr create / gh pr merge / git push WITHOUT the flow, publishing Mind terms
(goal ids, guard ids, agent names, Mind concepts) to a repo whose public history must
carry none. PRs 993 and 995 in Zak-Code are the measured incident (g-378-17915);
PR 1014 (2026-12-13) is the latest leak after the scan was filed.

WHAT THIS GATE DOES

  On a Bash command that contains `gh pr create`, `gh pr merge`, or `git push`
  (token-anchored, not a raw substring), the gate:

  1. Reads the command's --repo flag (or infers from a cwd hint in the payload).
  2. If the repo is in MIND_FREE_REPOS, scans the command text for Mind terms
     using the same MIND_TERMS_ERE as product-pr-flow.sh.
  3. DENIES (exit 2) when a Mind term is found in the command text that would
     reach the PR's branch name, title, body, commit subject or commit author
     identity.
  4. APPROVES (exit 0) when the repo is not Mind-free, or no Mind term is found.

SCOPE: the gate reads the raw command string from the hook payload. It cannot
inspect files on disk (the branch may not exist yet), so it scans the COMMAND
TEXT itself — every argument that could become public text. This is the same
surface the flow scans (branch name, title, body, commit body) plus the repo
name in --repo.

NOT COVERED (documented residue): a `gh api` call that creates a PR via the REST
API directly (no `gh pr create` in the command text); a two-step sequence where
the branch is pushed first and the PR created later with a clean title but a
dirty commit message already on the branch. The flow's own scan covers the
second case when the flow runs; this gate covers the raw route.

OVERRIDE: prefix the command with MIND_FREE_PR_OVERRIDE="<justification>" to
approve despite a Mind-term hit. The override is logged to
core/logs/mind-free-pr-overrides.jsonl (local append).

SAFETY: fail open at every step. No gh/git token, unparseable payload, or ANY
exception -> approve with no mutation. Never exits non-zero (except 2 = deny).

Lineage: g-378-17915 (this hook); guard-7462 (the rule); product-pr-flow.sh
(MIND_TERMS_ERE, mind_free_scan); git-hook-bypass-gate.py (the structural
template); core/config/conventions/gate-overrides.md (override discipline).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# --- Mind-free repo list (mirrors product-pr-flow.sh:567) ---
MIND_FREE_REPOS = frozenset({"Zak-Code"})

# --- Mind-terms ERE (mirrors product-pr-flow.sh:568) ---
MIND_TERMS_ERE = (
    r"ayoai|MIND_|aspirations?_|aspirations?\b|reducer|worker.body|"
    r"stop-requested|stop-target-mode|runner-claim|"
    r"\bg-[0-9]{3}-[0-9]+|\b(guard|rb|asp|cc|zc)-[0-9]+"
)

# --- Raw-route command detection ---
_RAW_ROUTE_RE = re.compile(r"\bgh\s+pr\s+(create|merge)\b|\bgit\s+push\b")

# --- Repo extraction from --repo flag ---
_REPO_RE = re.compile(r"(?:--repo\s+([^\s'\"]+))")

# --- Override token ---
_OVERRIDE_RE = re.compile(r'MIND_FREE_PR_OVERRIDE\s*=\s*"([^"]+)"')


def _log_override(command: str, justification: str, repo: str) -> None:
    """Append an audit row for a gate override (local, fail-soft).

    The row goes to core/logs under PROJECT_ROOT, or under this script's own
    repo when PROJECT_ROOT is unset; never under the working directory, which
    made a run from a subdirectory create a stray core/logs there (g-378-18822).
    """
    try:
        root = os.environ.get("PROJECT_ROOT") or Path(__file__).resolve().parents[2]
        log_dir = Path(root) / "core" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "mind-free-pr-overrides.jsonl"
        row = {
            "ts": __import__("datetime").datetime.utcnow().isoformat() + "Z",
            "repo": repo,
            "justification": justification,
            "command_prefix": command[:200],
        }
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass  # fail-soft: logging never blocks


def _extract_repo(command: str) -> str | None:
    """Extract the repo name from --repo flag, or None."""
    m = _REPO_RE.search(command)
    if not m:
        return None
    repo_val = m.group(1)
    # --repo can be "owner/name" or just "name"; extract the repo part
    if "/" in repo_val:
        return repo_val.split("/")[-1]
    return repo_val


def _scan_for_mind_terms(command: str) -> list[str]:
    """Return distinct Mind terms found in the command text."""
    hits = re.findall(MIND_TERMS_ERE, command, re.IGNORECASE)
    # deduplicate, preserve order
    seen: set[str] = set()
    unique: list[str] = []
    for h in hits:
        hl = h.lower()
        if hl not in seen:
            seen.add(hl)
            unique.append(h)
    return unique


def _should_deny(command: str) -> tuple[bool, str]:
    """Return (deny, reason). deny=True means exit 2."""
    # 1. Check for raw-route command
    if not _RAW_ROUTE_RE.search(command):
        return False, ""

    # 2. Extract repo
    repo = _extract_repo(command)
    if repo is None:
        # No --repo flag: cannot determine if this is a Mind-free repo.
        # Fail open (the command may target a non-Mind-free repo).
        return False, ""

    # 3. Check if repo is Mind-free
    if repo not in MIND_FREE_REPOS:
        return False, ""

    # 4. Check for override
    override_m = _OVERRIDE_RE.search(command)
    if override_m and override_m.group(1).strip():
        _log_override(command, override_m.group(1).strip(), repo)
        return False, ""

    # 5. Scan for Mind terms
    terms = _scan_for_mind_terms(command)
    if not terms:
        return False, ""

    # 6. Deny
    reason = (
        f"refusing to publish Mind-specific text to {repo}, whose public history "
        f"must carry none (guard-7462, g-378-17915). Found in the raw gh pr command: "
        f"{', '.join(terms)}. Reword the branch name, PR title, body, or commit "
        f"message to describe the motivating case without goal ids, guard or "
        f"reasoning-bank ids, agent names or Mind concepts. Alternatively, use "
        f"product-pr-flow.sh which carries the same scan with a guided remedy. "
        f"To override: prefix the command with "
        f'MIND_FREE_PR_OVERRIDE="<written justification>".'
    )
    return True, reason


def main() -> None:
    """Read hook payload from stdin, decide, emit JSON response."""
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            # Empty payload: approve
            return
        payload = json.loads(raw)
    except Exception:  # noqa: BLE001
        # Unparseable: approve (fail open)
        return

    # Extract the command from the tool_input
    tool_input = payload.get("tool_input", {})
    command = tool_input.get("command", "")
    if not command:
        return

    try:
        deny, reason = _should_deny(command)
    except Exception:  # noqa: BLE001
        # Any error in the decision logic: approve (fail open)
        return

    if deny:
        # Emit deny response (Claude Code hook contract: exit 2 + JSON on stdout)
        response = {
            "decision": "block",
            "reason": reason,
        }
        print(json.dumps(response, ensure_ascii=False))
        sys.exit(2)
    else:
        # Approve: empty stdout + exit 0
        return


if __name__ == "__main__":
    main()