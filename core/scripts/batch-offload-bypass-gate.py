#!/usr/bin/env python3
"""batch-offload-bypass-gate.py — advisory PreToolUse hook ( stage 2).

plan g-115-12573 section 3, "Advisory hook (rack-side)": a PreToolUse hook on
the rack host's agent containers FLAGS a full suite started directly (pattern:
the suite invocation without the wrapper in the command), prints the wrapper
path, and RETURNS ALLOW. Advisory only — enforcing (deny) mode is armed only
after a measured clean week (zero direct suite starts on the rack for 7 days
AND zero offload incidents); that gate has not run, so this hook is advisory
forever until it does.

The hook is rack-local: it never touches zakpod1. It reads the PreToolUse
stdin JSON ({"tool_input": {"command": "..."}}), matches the command against
the DIRECT-SUITE pattern below, and prints the advisory to stderr (the
channel operators and agent turns actually see). Exit 0 = allow, ALWAYS —
this hook cannot block a tool call in advisory mode; the settings slot is
the only wiring change.

Pattern (what counts as "a full suite started directly"):
  * the command names the suite runner — `run-full-suite.sh` (the thin bash
    wrapper) or `run-full-suite.py` (the chunked driver) — in an INVOCATION
    shape: an executable word (bash/sh/python3/python/py/nohup/env) precedes
    it within the same simple command, or the runner path itself is
    executable-preceded. Reading, grepping, or mentioning the file in prose
    (grep ... run-full-suite.sh, echo 'see run-full-suite.sh') does NOT
    match: the executable-precedence requirement keeps the hook off its own
    tail — every triage and census command in this fleet names the runner.
  * EXCLUDED (already on the chokepoint): the command also names the
    wrapper — `batch-job.sh` or `batch-offload-run.sh`. run-full-suite.sh's
    own wired path calls batch-job.sh with the suite command as the payload
    (the payload string contains run-full-suite.py), so the wrapper name in
    the same command line is the discriminator.
  * EXCLUDED: --triage. Triage re-reads chunk logs; it starts no suite and
    offloads by design (see run-full-suite.sh's triage note) — flagging it
    would teach the agent to route the one half that must never offload.

The wrapper path is resolved, not hardcoded: $WORLD_PATH (set by
bash-agent-inject's environment on injected calls) else
$CLAUDE_PROJECT_DIR/.mind-data/world (the local-path posture this repo uses;
core/config/conventions/external-paths.md). A missing world tree means the
chokepoint is not installed here — the hook says so instead of pointing at a
path that does not exist.
"""
import json
import os
import re
import sys

RUNNER_RE = re.compile(
    r"\b(bash|sh|zsh|python3?|py|nohup|env|setsid|time)\b[^\n|;&]*?\brun-full-suite\.(?:sh|py)\b"
)
WRAPPER_RE = re.compile(r"batch-job\.sh|batch-offload-run\.sh")
TRIAGE_RE = re.compile(r"--triage")


def wrapper_path():
    for base in (os.environ.get("WORLD_PATH"),
                 os.environ.get("CLAUDE_PROJECT_DIR")):
        if not base:
            continue
        for candidate in (os.path.join(base, "scripts", "batch-job.sh"),
                          os.path.join(base, ".mind-data", "world", "scripts", "batch-job.sh")):
            if os.path.isfile(candidate):
                return candidate
    return None


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except (ValueError, TypeError):
        return 0  # unparseable stdin is not a suite start; allow silently
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not isinstance(command, str) or not command:
        return 0
    if TRIAGE_RE.search(command):
        return 0  # triage: never offloaded, never flagged
    if WRAPPER_RE.search(command):
        return 0  # already on the chokepoint
    if not RUNNER_RE.search(command):
        return 0  # not a direct suite invocation
    wp = wrapper_path()
    sys.stderr.write(
        "[batch-offload-bypass-gate] ADVISORY (g-115-12645 stage 2, plan g-115-12573 §3): "
        "a full suite start WITHOUT the batch-offload wrapper.\n"
        "  wrapper: %s\n"
        "  run-full-suite.sh's framework half now routes through the wrapper BY DEFAULT "
        "(kill-switch / env flag / admission refusal run it locally, logged); a direct\n"
        "  invocation of the runner bypasses that chokepoint. Advisory only — this hook "
        "returns ALLOW;\n"
        "  enforcing mode arms only after a measured clean week (zero direct suite starts "
        "for 7 days AND zero offload incidents).\n" % (wp or "<not found — world tree with the wrapper is not visible from this hook>")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
