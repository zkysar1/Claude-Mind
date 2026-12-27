# Convention Index

Referenced from `CLAUDE.md` § "Convention Index". Loaded on demand — never in the hot path.
Moved here from CLAUDE.md on 2026-12-18 to keep the always-loaded preamble short.

Schema, script API, or protocol details for any subsystem — read from `core/config/conventions/`:

| File | Topics |
|------|--------|
| `aspirations.md` | Aspiration JSONL schema, script API, archival |
| `pipeline.md` | Pipeline JSONL schema, script API |
| `experience.md` | Experience archive schema, script API |
| `reasoning-guardrails.md` | Reasoning bank + guardrails JSONL |
| `pattern-signatures.md` | Pattern signatures schema, script API |
| `spark-questions.md` | Spark questions schema, script API |
| `journal.md` | Journal index schema, script API |
| `tree-retrieval.md` | Retrieval engine, tree scripts |
| `goal-schemas.md` | Goal verification, scoring |
| `goal-selection.md` | Mandatory goal-selector.sh |
| `risk-lines.md` | What the Program depends on: deriving, states, refocus/look/hold |
| `session-state.md` | State machine, session scripts, two-tier layout, background jobs |
| `agent-dir-resolution.md` | Sync-site tables, cross-agent glob consumers (see above) |
| `infrastructure.md` | Error response, infra health, knowledge reconciliation |
| `secrets.md` | Credentials, env-read.sh |
| `working-memory.md` | WM schema, wm-*.sh API |
| `curriculum.md` | Curriculum schema, gate types |
| `handoff-working-memory.md` | Handoff schema, blocker tracking |
| `compact-recovery.md` | Compact recovery, slot restoration |
| `meta-strategies.md` | Meta-strategy schemas, imp@k |
| `skill-quality.md` | Skill quality evaluation |
| `board.md` | Message board schema, directive payload |
| `history.md` | File versioning `.history/`, changelog |
| `external-paths.md` | `local-paths.conf` format, external path config |
| `precision-encoding.md` | Precision manifest, Verified Values |
| `agent-spawning.md` | Spawning context injection, repo safety tiers |
| `retrieval-escalation.md` | 3-tier retrieval: tree → codebase → web |
| `exhaustive-search-before-negation.md` | Search protocol before negative conclusions |
| `resource-locators.md` | Stable-fact locator schema |
| `coordination.md` | Multi-agent: claims, board, circuit breaker, directives, team state |
| `partner-liveness.md` | Liveness-check.sh verdicts, corroboration protocol |
| `defer-routing.md` | defer_reason chokepoint, Layer-D auto-conversion |
| `loop-terminal-protocol.md` | Terminal-call contract, ScheduleWakeup facts |
| `stop-signal-writers.md` | Authorized `stop-requested` / `agent-state` writers: triggers, invariants |
| `constitutional-rings.md` | Three-ring governance model |
| `learning-routing.md` | "Where does this learning go?" — ten-store decision tree |
| `encoding-triggers.md` | Encoding/tree-update trigger catalog |
| `python-invocation.md` | Windows Python shim, `py -3` fallback |
| `gate-overrides.md` | `--override-all`, flag precedence, audit ledger |
| `audit-baselines.md` | `meta/audit-baselines.yaml` schema, verdicts, /verify-learning integration |
| `maker-change.md` | What a Mind does when its maker changes its story, rules or work list |
| `temp-store.md` | Agent temp store, temp-vs-scratch lifecycle |
| `artifact-reference-integrity.md` | D3 decision: dangling-ref remedy is FOLDING |
| `domain-recipe-seed-purity.md` | Domain-specific upgrade recipes in the seed |
| `fleet-secret-provisioning.md` | Bootstrap-key vault provisioner |
| `transfer-bundle-export-shape.md` | OKF-aligned export shape for transfer bundles |
| `governed-store-write-classes.md` | Merge-protected vs fence-only store classification |
| `world-contract.md` | ENVIRONMENT_ID / COMMONS_POLICY, cross-world guardrails |
| `cross-deployment-channel.md` | **This world is not alone.** Peer deployments, `environments/*.yaml` registry, live board channel, `peer-board-post.sh` |
| `hot-path-size-budget.md` | Always-loaded prose may not GROW; CLAUDE.md + unscoped rules stay ≤150k chars: `commit-msg` refuses both; `hot-path-size-gate.sh --check --no-ratchet` reports |
| `category-registry.md` | Category registry: label to id to tree node |
| `body-manners.md` | The one loop's manners for a Mind that has a body: keep-or-retire list, seeds out, send hold, first aspire, keep ask, park, selector contract, state files |
| `history-purge.md` | Taking a path out of git history: the twin tool, the purge list, the proof a clone needs, run order, the pending exit |
| `audit-before-concluding.md` | Check that a field exists in a store before counting it: `audit-schema-gate.sh` |
| `booked-run.md` | A run booked for a stated goal and length: `booking.json`, the tick, the idle brake, every way it can end early |
| `character-loop.md` | The old game-character loop, being retired and no yardstick (that is the one loop, `body-manners.md`): selector, entry, `character-next.sh`, `character-record.sh`, first context |
| `claim-kinds.md` | The kind tag a claim carries, its syntax, the evidence each kind needs |
| `commons-contribution.md` | What a world may share with a commons: queue and send stages, arming, ledger rows, refusal reasons |
| `confidence-calibration-ledger.md` | Pairs an entry's declared confidence with what later happened to its claim |
| `confidentiality-scan.md` | The gate that reads a planted tree for private data before it ships: exit codes, clearing a block |
| `decision-rules.md` | The `## Decision Rules` section of a tree node: IF-THEN format, when to write, promotion to guardrails |
| `destructive-op-gate.md` | The Bash refusal behind archive-before-delete: what is refused, the proof it accepts, known limits |
| `domain-hooks.md` | How core pseudocode runs a world's own steps: three patterns, the hook slots |
| `domain-overlay-pattern.md` | Script settings that vary per deployment: generic core file plus `world/config/` overlay |
| `evidence-envelope.md` | JSON evidence an agent passes to a gate that supports overrides (`--evidence`) |
| `full-suite-run-reading.md` | How to run a long test suite and read its VERDICT: pacing, traps, live-fleet exception |
| `gate-parity-check.md` | Audit that every gate id seen in telemetry is registered in `gates.yaml` |
| `goal-titles.md` | The standard for a goal title, its check, overrides, how a rule moves from warning to refusal |
| `grants.md` | GRANT records between worlds (influence, membership, read access): schema, `grants.sh` |
| `ground-truth-citation.md` | The write-time gate on world claims that name no source |
| `health-ledger.md` | Per-agent self-health series: detecting a decline, tracing it to a change, tiered revert |
| `hook-dispatcher.md` | One Pre and one Post hook slot: the hook registry, how results fold, failure behaviour |
| `idle-sleep-research.md` | The gate that wants research started before a long idle sleep |
| `l1-taxonomy-changes.md` | User-approved protocol for changing the knowledge tree's top-level domains |
| `lesson-regression-check.md` | Testing a new lesson against goals that already worked, before it is written |
| `liveness-peer-collision.md` | A `retired` liveness verdict on a name that is also a peer deployment's |
| `log-credential-write-gate.md` | The write-time refusal of a log statement that carries credentials |
| `micro-void.md` | Voiding a micro-hypothesis that can no longer resolve: `reflect-bookkeeping.sh micro-void` |
| `negative-conclusions.md` | Evidence a "can't", "isn't there" or "is broken" claim needs; silent-failure catalogue |
| `outcome-ledger.md` | `world/knowledge/outcomes.yaml`: capabilities to demonstrate, proof levels, consumers |
| `paired-data-audits.md` | Auditing two stores that should match one to one: set difference both ways, never a net count |
| `perception-module.md` | The shared perception interface, its delivery contract, the reaction step |
| `preconditions.md` | `verification.preconditions`: predicate types, `after_ref`, evaluation, deferral |
| `product-repo-staleness-visibility.md` | How an agent learns that a product checkout is behind origin |
| `promotion-cycle.md` | Which changes may move between deployments, in which direction, under which gate |
| `promotion-runbook.md` | Step by step: cutting a release and promoting it one hop down |
| `pull-promotion.md` | How a downstream Mind adopts a release from staging |
| `recovery-gate.md` | The six conditions for automatic recovery of a crashed runner: `recovery-gate.sh` |
| `reducer-promotion.md` | Spec, off by default: the six gates before a worker may become the reducer |
| `replay-exclusion.md` | Goal ids whose capture entries a replay must neither read nor drain |
| `replay-reconsolidation-check.md` | The test for "does a stored entry already state this lesson?" |
| `retrieval-triggers.md` | Every point where accumulated knowledge is loaded, the invocation table, why two queries |
| `rules-loading.md` | How `.claude/rules/` reaches the model, `paths:` scoping |
| `sealed-surfaces.md` | Refusing a call that would print a sealed value: config schema, decision order |
| `stdin-json-inputs.md` | Passing JSON on stdin: quoted heredoc, never `echo` |
| `subagent-write-census.md` | Which store writers refuse a subagent, which delegate, which are exceptions |
| `worker-goal-filing.md` | When a worker Body may file a goal, and when it relays instead |
| `worker-loop-rare-branches.md` | Worker-loop steps most cycles skip: manual preamble, merge escalation, parking, a lost claim |
| `worker-relay.md` | Where a worker Body's `/encode-session` output goes: lane mapping, entry shape |
| `world-tick-jobs.md` | `world/config/tick-jobs.yaml`: a world's own scheduled jobs on each box, the framework's own list |

Every file in `core/config/conventions/` had a row on 2026-12-23. A newer one may not: `ls core/config/conventions/` is the full list. On-demand specs: `core/config/{hypothesis,knowledge}-conventions.md`, `core/config/architecture-reference.md`, `core/config/verification-checklist{,-domain-specific}.md`, `core/config/status-output.md`.
