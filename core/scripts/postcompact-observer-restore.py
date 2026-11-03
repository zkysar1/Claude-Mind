#!/usr/bin/env python3
"""Post-compaction re-prime for an OBSERVER session (reader or assistant) -- .

Called by postcompact-restore.sh at the one branch where it declines a session that is
neither the runner nor a worker Body, with MIND_AGENT and MIND_SID exported. Prints a
bounded banner to stdout, which Claude Code injects into the fresh context
(core/config/conventions/compact-recovery.md). Stdout is that channel, so diagnostics go
to stderr only.

A session primes once, at its start: the Session Start Protocol reads the mode file and
runs /prime. Autocompact drops both, and the runner guard (which stays exactly as it was)
sends this session nothing, so an assistant that runs for days across compactions answers
from a context that no longer holds its Self, its rules of engagement or the CRITICAL core.

The banner has two halves:
  - the mode contract, lifted at run time from core/config/modes/<mode>.md: deterministic,
    no model compliance needed, and never a second copy of the contract;
  - a directive to run a FIXED set of three read-only reads (REPRIME_READS): Self, the
    reasoning-bank recency window, and the CRITICAL always-load core. It names the same
    surfaces the worker loop's light prime reads, and no new store access is invented here.

It never prints the runner's resume imperative and never touches the runner guard.
Every failure leaves the old behaviour: no stdout and exit 0.

# Rationale (WHY a separate path, and the cost bound): core/config/rationale/observer-compact-reprime.md
"""
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# A session in one of these modes is an observer. Anything else ('autonomous', empty,
# unknown) gets nothing: this path must never speak to a session that might be a runner.
OBSERVER_MODES = ("reader", "assistant")

# Level-2 headings (matched by prefix) lifted from core/config/modes/<mode>.md. An
# allowlist, not a denylist: assistant.md opens with a Session-Start Sync step that RUNS
# a fetch-and-merge, and replaying that on every compaction is not what a restore is for.
# A section a mode file later grows stays out until it is added here on purpose.
MODE_SECTIONS = {
    "assistant": ("Write Permissions", "Retrieval-First", "Loop Restrictions", "Interaction Rules"),
    "reader": ("Write Restrictions", "Loop Restrictions", "Retrieval", "Escalation"),
}

# The most the lifted contract may add to the banner. The mode files are a few KB today;
# the cap is what keeps "bounded" true after someone grows one.
CONTRACT_CAP_BYTES = 6000

# The fixed read set. Each entry is one surface the worker loop's light prime (Phase -0.5)
# or /prime already reads; a test pins every command against its source so this list
# cannot drift from them. {self_path} is filled at run time.
REPRIME_READS = (
    "Read {self_path}",
    "Bash: bash core/scripts/reasoning-bank-read.sh --recent",
    "Bash: bash core/scripts/guardrail-manifest.sh --critical-only",
)

# Named in the banner as ON DEMAND and explicitly not part of the re-prime.
ON_DEMAND = (
    "the full guardrail id index (bash core/scripts/guardrail-manifest.sh)",
    "The Program (bash core/scripts/world-cat.sh program.md)",
)


def log(msg):
    print("[postcompact-observer] " + msg, file=sys.stderr)


def effective_mode(binding_mode, agent_state, agent_wide_mode):
    """The mode of a session that is neither runner nor worker, or None for 'say nothing'.

    The session's own binding wins: an observer beside a live loop is bound reader or
    assistant while the agent-wide file says autonomous, and that file belongs to the
    runner. Only when the binding does not say (a session that was /stop-ed keeps the
    autonomous binding it started with) does the agent-wide mode speak, and only while
    the agent is IDLE: on a RUNNING agent that file is the runner's, not this session's.
    """
    binding_mode = (binding_mode or "").strip().lower()
    if binding_mode in OBSERVER_MODES:
        return binding_mode
    if (agent_state or "").strip().upper() == "IDLE":
        wide = (agent_wide_mode or "").strip().lower()
        if wide in OBSERVER_MODES:
            return wide
    return None


def extract_sections(md_text, wanted):
    """(sections, missing): the level-2 sections of md_text whose heading starts with each
    wanted name, verbatim and in the order wanted; `missing` names the ones not found."""
    sections = []
    current = None
    for line in md_text.splitlines():
        if line.startswith("## "):
            current = (line[3:].strip(), [line])
            sections.append(current)
        elif current is not None:
            current[1].append(line)
    found, missing = [], []
    for name in wanted:
        hit = next((s for s in sections if s[0].startswith(name)), None)
        if hit is None:
            missing.append(name)
        else:
            found.append("\n".join(hit[1]).rstrip())
    return found, missing


def clip(text, cap_bytes, marker):
    """text, or its leading whole lines plus marker, never longer than cap_bytes in UTF-8."""
    if len(text.encode("utf-8")) <= cap_bytes:
        return text
    room = max(cap_bytes - len(marker.encode("utf-8")) - 1, 0)
    head = text.encode("utf-8")[:room].decode("utf-8", errors="ignore")
    if "\n" in head:
        head = head[: head.rfind("\n")]
    return head.rstrip() + "\n" + marker


def contract_text(mode, modes_dir):
    """The lifted mode contract for `mode`, or '' (with a stderr note) if it cannot be read."""
    path = os.path.join(modes_dir, mode + ".md")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            md = fh.read()
    except OSError as exc:
        log("mode file unreadable (%s) -- the banner goes out without the contract" % exc)
        return ""
    found, missing = extract_sections(md, MODE_SECTIONS[mode])
    if missing:
        log("%s.md has no section starting %s -- lifted without it" % (mode, ", ".join(missing)))
    marker = "... (contract clipped; read core/config/modes/%s.md for the rest)" % mode
    return clip("\n\n".join(found), CONTRACT_CAP_BYTES, marker)


def render_banner(agent, sid, mode, state, self_path, contract):
    reads = [r.format(self_path=self_path) for r in REPRIME_READS if self_path or "{self_path}" not in r]
    numbered = "\n".join("  %d. %s" % (i, r) for i, r in enumerate(reads, 1))
    running = ""
    if (state or "").strip().upper() == "RUNNING":
        running = (
            "An autonomous loop is RUNNING for this agent and owns its state. You are an\n"
            "OBSERVER beside it: make no agent-state, agent-mode or signal writes, and do\n"
            "not race its sync.\n"
        )
    parts = [
        "=== CONTEXT RESTORED (post-compaction, %s session) ===" % mode,
        "",
        "BINDING: who you are, read from this session's own binding and the agent's",
        "state files, not from the summary above. If the summary says otherwise,",
        "this is right.",
        "  agent:          %s" % agent,
        "  session:        %s" % sid,
        "  mode:           %s" % mode,
        "  agent state:    %s" % (state or "UNINITIALIZED"),
        "  your Self:      %s" % (self_path or "(no self.md found for this agent)"),
        "",
        "THIS IS AN INTERACTIVE %s SESSION, NOT A LOOP. There is no in-flight goal to" % mode.upper(),
        "resume and nothing to continue on your own initiative: answer the user's next",
        "message. Never invoke /start, /stop or /open-questions. Never invoke",
        "Skill(aspirations) or Skill(worker-loop), run the loop, or invoke boot.",
    ]
    if running:
        parts.append(running.rstrip("\n"))
    parts += [
        "",
        "RE-PRIME: the compaction dropped what /prime loaded. Before your next",
        "substantive answer, run these READ-ONLY reads. The set is fixed; do not widen it:",
        numbered,
        "They change nothing in any store. These stay on demand and are NOT part of this",
        "re-prime:",
    ] + ["  - " + item for item in ON_DEMAND]
    if contract:
        parts += [
            "",
            "YOUR %s MODE CONTRACT, lifted from core/config/modes/%s.md:" % (mode.upper(), mode),
            "",
            contract,
        ]
    parts += ["", "==========================================="]
    return "\n".join(parts) + "\n"


def _read_word(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def main():
    agent = os.environ.get("MIND_AGENT", "").strip()
    sid = os.environ.get("MIND_SID", "").strip()
    if not agent or not sid:
        log("MIND_AGENT or MIND_SID unset -- nothing to restore")
        return 0
    from _paths import CONFIG_DIR, PROJECT_ROOT, agent_dir, agent_state_dir
    from _session_binding import resolve_binding

    adir = agent_dir(agent)
    state_dir = agent_state_dir(agent)
    binding = resolve_binding(sid, PROJECT_ROOT)
    binding_mode = binding.mode if binding else None
    state = _read_word(state_dir / "agent-state") or "UNINITIALIZED"
    # An absent agent-mode file reads as 'reader' everywhere else (session-mode-get.sh).
    agent_wide = _read_word(state_dir / "agent-mode") or "reader"

    mode = effective_mode(binding_mode, state, agent_wide)
    if mode is None:
        log("no observer mode for this session (binding=%s, state=%s, agent-mode=%s) -- printing nothing"
            % (binding_mode, state, agent_wide))
        return 0

    self_file = adir / "self.md"
    self_path = str(self_file) if self_file.is_file() else ""
    banner = render_banner(agent, sid, mode, state, self_path,
                           contract_text(mode, str(CONFIG_DIR / "modes")))
    sys.stdout.write(banner)
    sys.stdout.flush()
    log("emitted the %s re-prime banner (%d bytes)" % (mode, len(banner.encode("utf-8"))))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # fail open: a restore that cannot run must not break the hook
        log("ERROR %s: %s -- nothing was restored" % (type(exc).__name__, exc))
        sys.exit(0)
