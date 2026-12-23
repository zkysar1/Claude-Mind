# Convention Index

Referenced from `CLAUDE.md` § "Convention Index". Loaded on demand — never in the hot path.
Moved here from CLAUDE.md on 2026-12-18 to keep the always-loaded preamble short; the rows are unchanged.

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

Additional files exist in `core/config/conventions/` beyond those listed. On-demand specs: `core/config/{hypothesis,knowledge}-conventions.md`, `core/config/architecture-reference.md`, `core/config/verification-checklist{,-domain-specific}.md`, `core/config/status-output.md`.
