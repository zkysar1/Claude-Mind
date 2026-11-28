---
description: "A deep code closure may claim tests pass only after the area's FULL suite (run-full-suite.sh, gradlew, npm test); read the VERDICT first."
paths:
  - "core/scripts/**"
  - "core/tests/**"
  - "core/config/**"
  - "mind_api/**"
  - ".claude/skills/**"
  - ".claude/rules/**"
  - "pytest.ini"
---

<!--
  Path-scoped (g-115-6469) ONLY because core/scripts/full-suite-imperative-gate.{sh,py},
  a PreToolUse[Bash] hook on pytest / run-full-suite / gradlew, re-delivers this
  rule's behavioural heads at the moment of use: a path-scoped rule is NOT
  re-injected after a compaction, which is exactly when a closure can land.
  IF THAT HOOK IS EVER REMOVED OR DISABLED, UNSCOPE THIS RULE IN THE SAME CHANGE
  (pinned by test_full_suite_imperative_gate.py). Why: the rationale file below.
-->

# Run Full Suite After Deep Code Closure

The incidents and measurements behind every section live in
`core/config/rationale/run-full-suite-after-deep-code.md`, and dated per-run
records live in `world/readings/run-full-suite-baselines.md`. Add evidence there,
never here.

## Principle

When closing a deep code goal that modifies production logic, "all tests pass"
must mean the FULL test suite for the module/package — not just the targeted
new tests written for the change. Targeted tests are necessary but not
sufficient: they confirm the new behavior is right, but they cannot detect
regressions in adjacent code paths that the change broke as a side effect.

## The second axis: ENVIRONMENT (guard-1515@ayoai-mind)

Everything below this line is about breadth of TEST SELECTION. A regression can
satisfy that axis completely and still ship, because a suite result is a claim
about **one box's environment**, not about the code (g-335-264: a full Gradle
suite green on a box with a populated API key, red wherever it is unset).

**When a change reads any environment input — env var, credential, locale, TZ,
`$HOME`, a file outside the repo — a green suite on your box is not evidence
until you re-run the affected tests with that input ABSENT:**

```bash
env -u OPENAI_API_KEY -u GROQ_API_KEY ./gradlew cleanTest test --no-daemon  # not a bare test: UP-TO-DATE (guard-2621@ayoai-mind)
```

Generalise per input, not per name: `env -u <VAR>` for each var the diff reads.
The unset case is the one CI runs and the one your box hides. This axis is
ORTHOGONAL to test selection: a closure claiming "all tests pass" on an
env-reading change owes both.

## Scope

Applies when ALL of the following hold:

1. The goal's outcome class is `deep` (not routine).
2. The goal touched production code under one of:
   - **Mind framework**: `core/scripts/*.py`, `mind_api/src/*.py`,
     `core/scripts/*.sh` (production wrappers, not test scripts),
     `.claude/skills/*/SKILL.md` (skill pseudocode that scripts execute),
     `.claude/rules/*.md` (behavioral rules — qualitative review only).
   - **Product workspace** (`AGENT_WRITE_PATH` — sibling repos the agent
     is permitted to write to): any repo with uncommitted changes from
     this goal.
3. The closure is about to claim "all tests pass," "tests green,"
   "verification successful," or equivalent in Phase 5 verify.

The rule does NOT apply to pure documentation goals (changelog, journal,
tree node edits without script behavior changes) or routine closures
(simple presence checks).

## Which tier satisfies this rule (g-115-9602, 2026-09-10)

A deep-code closure owes more than its targeted tests; two tiers can pay it
(USER DIRECTIVE: smaller and self-serve for each agent, verbatim in the
rationale). Choose with the rule below, not by reflex.

**FAST — `bash core/scripts/run-scoped-suite.sh`.** Runs only the tests that
reference what changed. Self-serve: your own box, no quiet window, no tree lock,
no queue, no peer coordination — safe beside a live daemon and from a worker
Body. The verdict is TRI-STATE and **an empty selection is NOT a pass**:
`0 PASS | 1 FAIL | 2 INCONCLUSIVE | 3 setup`.

**THE FAST TIER SUFFICES when ALL FOUR hold:**
(a) verdict is PASS — a NON-EMPTY selection ran green — or a FAIL whose
    `--triage` block reads `FAST TIER: QUALIFIES` (every red pre-existing,
    owned by a goal naming the TEST, and outside the change). Quote the block;
(b) `unmapped_files` is empty — every changed file mapped to at least one test
    (`PASS_WITH_GAPS` does NOT qualify, which is why it exits 2);
(c) `selected_share_pct` is small — a hub change fanning out to a large share is
    the tier telling you to run the full one;
(d) the change touches none of the machinery in the next paragraph.

**THE FULL RUN IS GENUINELY REQUIRED when ANY holds:** the tier returns
INCONCLUSIVE for any reason (empty selection, an unmapped file, timeout) or a
FAIL that `--triage` does not qualify (a red that REACHES the change owes the
full run on a box where that test PASSES); the change touches `pytest.ini`, a
`conftest.py`, `_paths.{py,sh}`, the storage backend, or the runner scripts
THEMSELVES (`run-full-suite.*`, `run-scoped-suite.*`) — **a tier cannot
certify a change to itself**; or a release/promotion is being cut.

Record WHICH tier you ran and why, exactly as you would record a full run.

## Scope: THREE testpaths, not one (g-115-3748, 2026-07-31)

`pytest.ini` declares THREE testpaths: `core/scripts/tests`, `core/tests/gates`
and `mind_api/tests`. `bash core/scripts/run-full-suite.sh` resolves its roots
from that config, so a new test tree joins by being declared there, and it has
collected all three since 2026-08-20 (g-115-6942). Prefer it over every bare
`pytest <path>` command below: those are accurate for targeted runs and NOT
sufficient for a deep-code closure claim.

Lasting lesson (guard-1760@ayoai-mind): the runner reports what it RAN, never what it
declined to look for. When a suite's scope is configurable, check the config
against the runner before trusting a green. `DEFERRED_TESTPATHS`
(announced-and-skipped, opt-in `RUN_DEFERRED=1`) stays for future trees; empty
is its designed end state.

Two traps that bite before any triage are stated once, in the run method
(`core/config/conventions/full-suite-run-reading.md`): a
second run live at the same time (item 9) and a `VERDICT: GENUINE` that is false
(item 2).

## Live-Daemon Exception (own-cloud, 2026-05-31)

When a **live own-cloud daemon is serving autonomous agents on this repo**
(`mind_api/state/daemon.port` present + healthy), do NOT run the unrestricted
`pytest core/scripts/tests` suite. The daemon-lifecycle integration tests (e.g.
`test_daemon_orphan_prevention.py`, which spawns daemons against the real
`mind_api/state/`) hijack the live `daemon.port`, route the running agents onto
a transient `LocalBackend`, and leave local-only write residue (split-brain).

1. Run the daemon-SAFE suite, **prepending `STORAGE_BACKEND=local`**. The prefix
   is MANDATORY, not optional, whenever the box runs `STORAGE_BACKEND=own-cloud`:
   `STORAGE_BACKEND=local python -m pytest core/scripts/tests -m "not daemon_integration"`.
   - The `daemon_integration` marker (registered in `pytest.ini`) tags the tests
     that spawn REAL subprocess daemons deliberately and/or count system-wide
     `mind_api.src` processes. **It does NOT bound the set of tests that CAN spawn
     one.** Any daemon-backed wrapper reaches `rt_ensure_running` → rc=3 →
     `rt_spawn`, or `mind-api-start.sh` directly. With `RUNTIME_DIR` unset, that
     claims the SHARED `mind_api/state/daemon.port` and force-kills the live
     daemon. Both chokepoints now REFUSE the spawn when `PYTEST_CURRENT_TEST` is
     set and `RUNTIME_DIR` is not (g-115-3329), so a test that needs its own daemon
     MUST set `RUNTIME_DIR`.
   - Without the pin, the suite is NOT hermetic on an own-cloud box. A test
     subprocess inherits own-cloud through `env = os.environ.copy()`, and
     `OwnCloudBackend._s3_key` derives the S3 key from `customer_prefix+env_id+`
     filename, NOT from the `MIND_WORLD` tmp override. So a tmp fixture write
     lands on the PRODUCTION key and truncates the real store (2026-07-09).
     `STORAGE_BACKEND=local` keeps every tmp write on the tmp filesystem.
   - **Pin it for ANY test runner, not only pytest**: a bash aggregator OR a
     direct `python3 test_*.py` too. Bash aggregators that exec `main()`-style
     world-writing tests MUST pin it themselves (`run-asp-257-suite.sh`
     `export`s it at the top). The conftest autouse pin (g-115-1875) protects
     ONLY pytest-collected tests. See guard-955@ayoai-mind and rb-2983@ayoai-mind.
   - **Pin the test runner's own process only, never a loop close or a script that
     reaches git or a wrapper**: a pin reaches every child; the launcher now scrubs
     its shared-daemon spawn (g-115-13498; rationale: "Why the pin stops at the
     runner's own process").
2. Defer ONLY the `daemon_integration` subset to a quiescent window (agents
   stopped) or a separate clone / CI:
   `python -m pytest core/scripts/tests -m daemon_integration`.
   Narrate "daemon_integration subset deferred to quiescent window" — NOT "full
   suite deferred" (the rest ran).

`RUNTIME_DIR` (honored by `lifecycle.runtime_dir`, `mind-api-start.sh`'s
`RT_DIR`, and `owncloud_sync.py`) lets a test spawn an isolated daemon whose
`daemon.pid/port` live in a tmp dir. It does NOT make the system-wide
process-counting orphan test safe, so that one keeps the marker. This is a scoped
exception, not a repeal: the full unrestricted suite still runs whenever no live
daemon is present. Enforced by `guard-672@ayoai-mind`.

### Reading and pacing a long run (moved 2026-11-26)

HOW to run a long suite and read what it prints (the VERDICT, the chunk ladder,
the three traps, sanctioned pacing, the Live-Fleet Exception), with this rule's
Advisory Enforcement and Cross-references, is
`core/config/conventions/full-suite-run-reading.md`
(`load-conventions.sh full-suite-run-reading`). Read it before a full run. Its
heads: check for a live run first,
`bash core/scripts/proc-match.sh run-full-suite`; read the `VERDICT` line
before any number; never pipe the runner; a worker must not detach a run,
because that voids it. `full-suite-imperative-gate` re-delivers the VERDICT and
pipe heads when a suite starts.

## Required Full-Suite Commands (per code area)

### Mind framework

| Path touched | Full-suite command | Pass criterion |
|---|---|---|
| `core/scripts/*.py` (non-test) | `bash core/scripts/run-full-suite.sh` (covers all three testpaths + the invisible and domain halves). The narrower `python -m pytest core/scripts/tests` is fine for a targeted re-run but is NOT sufficient for a closure claim — see § Scope: THREE testpaths. | exit code 0, all collected tests pass |
| `core/scripts/gates/capability.py`, `capability-gate.py`, or the defer→Unblock path in `aspirations.py` | ALSO run `bash core/scripts/tests/run-asp-257-suite.sh` — 4 of its 6 suites are `main()`-style files pytest collects 0 tests from, so pytest-green says NOTHING about them (g-115-2343 / rb-3678@ayoai-mind) | aggregator prints `6/6 suites passed` |
| Any change whose test coverage lives in a pytest-INVISIBLE file — a `main()`-style `.py` (no top-level `def test_`) **or any `.sh`, which pytest cannot collect at all**. List them with `bash core/scripts/tests/run-invisible-suites.sh --list`. | `bash core/scripts/tests/run-invisible-suites.sh` — dynamic population runner; known-reds are quarantined inline with their tracking goal IDs. `run-full-suite.sh` invokes it automatically (g-115-3957); run it directly only when you want the invisible half alone. | runner exits 0 (`N/N files passed, M quarantined`) |
| `mind_api/src/*.py` | `STORAGE_BACKEND=local python -m pytest mind_api/tests -m "not daemon_integration"` — the fast targeted arm. `run-full-suite.sh` also collects this tree (g-115-6942), so a green full-suite run IS evidence about `mind_api/src`. | exit 0 |
| `core/scripts/*.sh` (production wrapper) | Whatever the wrapper's daemon endpoint suite covers — typically `python -m pytest core/scripts/tests -k <endpoint>` | exit 0 |
| `.claude/skills/*/SKILL.md` | Re-read the edited pseudocode + `bash core/scripts/domain-leak-check.sh`; if the change alters skill BEHAVIOR (not just prose), also `/verify-learning` for cross-skill grep checks. For BULK prose edits (extraction/reflow passes) ALSO run `py -3 core/scripts/line-class-diff-check.py <paths>` — report-only, per-class set-diff vs HEAD (g-115-7706: a bulk pass relocated front matter, blockquotes and bold directives while targeted tests, domain-leak-check AND the re-read were all green). Do NOT use `skill-evaluate.sh` here: it rates RUNTIME skill-on-goal performance, not a static SKILL.md edit. | re-read confirms intent; domain-leak-check clean; verify-learning passes if behavior changed; line-class diff reports no class removals |
| `.claude/rules/*.md` | No automated check — re-read the rule and confirm wording matches intent | manual review |
| `core/config/*.yaml` / `core/config/*.md` | Re-parse via affected consumers — `bash core/scripts/<consumer>.sh --dry-run` if available, otherwise `python -c "import yaml; yaml.safe_load(open('<path>'))"` | parse succeeds, no schema break |
| **External domain + meta paths** — `world/scripts/**`, `world/conventions/**`, `meta/**`. Neither git-tracked framework nor a sibling product repo. | `STORAGE_BACKEND=local python3 -m pytest "$WORLD_PATH/scripts/tests"` (pin mandatory — guard-955@ayoai-mind), or the world's `run-domain-tests.sh` hook. **ENFORCED at close (g-353-75)**: `domain-suite-gate.py` in `iteration-close.sh do_verify` refuses `status=completed` when this unit wrote a `$WORLD_PATH/scripts` file since the claim and that suite is NEWLY red (per-box ratchet) or uncollectable (`--override-domain-suite "<why>"`, logged). **`full-suite-recommender.sh` CANNOT SEE THESE PATHS** (external, gitignored; it detects changes via git): its `no code changes detected` there means "I cannot see", not "nothing changed" — say the recommender was *blind*, not quiet (guard-1947@ayoai-mind; read-side inverse of rb-1699@ayoai-mind). | domain pytest exits 0; shell units pass except pre-existing environment-gated quarantines, which must be named |

### Product workspace (sibling repos under `AGENT_WRITE_PATH`)

| Repo type | Full-suite command | Pass criterion |
|---|---|---|
| Java / Gradle | `./gradlew test --no-daemon` | `BUILD SUCCESSFUL` |
| Node.js / npm | `npm test` | exit code 0 |
| Python / pytest | `python -m pytest tests/ -v` | exit code 0 |
| Lua / Lune (if `tests/` exists) | `lune run tests/` | exit code 0 |
| (other runtimes) | Whatever the repo's CLAUDE.md or README documents as the full test command | exit code 0 |

Note: `world/conventions/post-execution.md` Step 2.b.1 already mandates
the product-repo full-suite as a pre-push build gate — but Step 2 fires
AFTER commit, when verify already claimed "all tests pass." This rule
fires BEFORE Phase 5 verify, in the window where false claims would land.

## Anti-patterns

- "All tests pass" in a Phase 5 verify narrative when only the targeted
  new test was run.
- Closing deep on `core/scripts/<wrapper>.sh` after running only the
  daemon roundtrip for that one endpoint — the suite catches regressions
  in OTHER endpoints the wrapper interacts with.
- Closing deep on a Java change after running `./gradlew test --tests
  <ChangedTestClass>` (single test class) — the full suite catches
  symmetry / contract tests in OTHER classes.
- Skipping the recommender banner because "I ran tests already" — if
  the banner asks for `pytest core/scripts/tests`, that exact invocation
  is the signal, not whatever subset ran during execution.
- Auto-running the suite from the gate (out of scope — deliberate LLM
  decision, advisory only).
