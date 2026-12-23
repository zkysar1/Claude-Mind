# Domain-Specific Verification Checklist (Framework Template)

This file is the **framework template** for deployment-specific verification
checks. It supplements `core/config/verification-checklist.md` (the framework
reference catalog).

## How the three-tier loading works

`/verify-learning` Step 1 loads three files in order:

1. `core/config/verification-checklist.md` — framework reference catalog
   (active checks live in the registry `core/config/verify-learning-checks.jsonl`,
   moved out of `verify-learning/SKILL.md` on 2026-08-18 — g-115-6689, guard-4767)
2. `core/config/verification-checklist-domain-specific.md` — **this file**:
   universal starter checks + commented-out examples of deployment-specific
   shapes
3. `world/verification-checklist.md` — the per-deployment overlay (seeded
   empty by `init-world.sh`; deployments grow it over time)

Step 1.1 (load-time sanity) emits a SOFT WARNING if any loaded file
contributes zero `Check:` lines AND the deployment has ≥10 completed goals.
That assertion exists because this file was a 23-line stub from 2026-04-06
to 2026-05-17, contributing zero checks, and `/verify-learning` never
surfaced the rot.

## Section ZA: Universal Starter Checks

These checks apply to ANY deployment of the Mind framework. They verify
the basic "the loop is alive and learning" properties that survive across
all domains. Keep this section here — even if you customize Section Z/ZZ/ZZZ
below, Section ZA gives every deployment a baseline.

Check: `world/program.md` exists and is non-empty (The Program — shared purpose). Bash: `test -s "$WORLD_DIR/program.md" && echo PASS || echo "FAIL: world/program.md is empty or missing — no shared purpose defined"`

Check: at least one aspiration in `world/aspirations.jsonl` has `status: active`. Bash: `bash core/scripts/verify-starter-checks.sh active-aspirations`

Check: the bound agent's `self.md` is non-empty and was updated within the last 90 days. Bash: `bash core/scripts/verify-starter-checks.sh self-md`

Check: at least one goal completed in the last 14 days (the agent is actually working, not dormant). Bash: `bash core/scripts/verify-starter-checks.sh recent-completions`

Check: no aspiration has been `in-progress` continuously for more than 7 days (catches stuck claims). Bash: `bash core/scripts/verify-starter-checks.sh stuck-claims`

## Section Z: Domain Infrastructure (deployment-specific)

Add checks specific to YOUR deployment's infrastructure. Examples:

<!--
Example: build tool passes compilation. Bash: `<your-build-command> && agent-name PASS || agent-name FAIL`
Example: test suite passes (all existing + new tests). Bash: `<your-test-runner> && agent-name PASS || agent-name FAIL`
Example: `agents/<agent>/infra-health.yaml` has component entries for your infrastructure
Example: IF any goal was skipped due to infrastructure blocker, infra-health.sh check <component> was called BEFORE the blocker was accepted
-->

## Section ZZ: Domain Behavior (deployment-specific)

Add checks for behaviors specific to YOUR deployment's domain. Examples:

<!--
Example: domain-specific output artifact was produced for at least one completed goal in the last 7 days
Example: domain-specific service is reachable (replace with your own probe)
Example: deployment-specific naming convention is enforced
-->

## Section ZZZ: Domain Testing Infrastructure (deployment-specific)

Add checks for the testing infrastructure specific to YOUR domain. Examples:

<!--
Example: test data fixture is present and within size budget
Example: integration test environment is reachable
Example: regression test baseline file is up to date
-->

## How to add a deployment-specific check

Two locations, two intents:

- **Universal-but-this-file**: a check that applies to most or all
  deployments but isn't intrinsic to the framework itself — add to Section ZA
  above. Bias toward few, broadly-applicable checks.
- **Per-deployment**: a check specific to YOUR domain (your build tool, your
  service, your data shape) — add to `world/verification-checklist.md`
  (created by `init-world.sh`, customized by your deployment). Use the same
  `Check:` line format.

The shape of a check (this is documentation, not an executable check —
the leading "Format:" prefix prevents it counting toward Step 1.1's
rot-detection assertion):

```
Format: <one-line description>. Bash: `<bash command that prints PASS/FAIL/WARN and exits 0 or 1>`
```

Conventions:
- Exit 0 + print starting with `PASS:` → check passes
- Exit 1 + print starting with `FAIL:` → check fails (verification report flags it)
- Exit 0 + print starting with `WARN:` → soft warning (surfaces but doesn't fail)
- Resolve `$WORLD_DIR` via `sys.path.insert(0,'core/scripts'); from _paths import WORLD_DIR` in Python one-liners
- Use `py -3` (not `python3`) for Windows compatibility per `core/config/conventions/python-invocation.md`
