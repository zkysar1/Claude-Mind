<!-- Body of /aspirations-execute's Phase 4 Encode-Stable-Facts Gate (G17). Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 534, 2026-12-25) so the common path stops loading it. Read when the gate exits 1, or when it is unclear whether a command is a discovery probe; the gate call itself stays inline in the skill. -->

## Phase 4: Encode-Stable-Facts Gate (G17)

```
# ── Encode-Stable-Facts Gate (G17) ─────────────────────────────────
# Before resource-access steps (SSH, AWS CLI, describe-*, list-*, find),
# enforce the three-probe threshold from .claude/rules/encode-stable-facts.md.
# When the goal's primary_action or description references a discoverable
# external resource (shared filesystem path, service endpoint, account
# ID, remote storage location), check whether a locator already exists BEFORE
# issuing discovery probes. The gate is called inline each time the
# agent is about to issue the Nth discovery command for a single resource.
#
# Contract: --resource-id <canonical id> --probe-count <int> [--override "<text>"]
# Exit 0 = pass (below threshold, locator found, or override). Exit 1 = block.
# When blocked: STOP probing, encode the discovered value as a locator in
# world/conventions/ before continuing. See core/config/conventions/resource-locators.md.
#
# Invocation (before each discovery probe for a given resource):
#   Bash: bash core/scripts/encode-stable-facts-gate.sh \
#            --resource-id "<resource identifier>" \
#            --probe-count <N>
#   IF exit 1: encode the value discovered so far as a locator, then
#              read the locator instead of probing further.
#
# Fail-open: gate errors (missing world dir, script crash) exit 0 —
# never blocks execution. The gate is advisory-loud, not hard-block.
# ── End Encode-Stable-Facts Gate ───────────────────────────────────
```
