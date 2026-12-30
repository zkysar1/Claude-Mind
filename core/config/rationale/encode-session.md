# Rationale: encode-session's incidents and its closing-step asymmetries

Referenced from `.claude/skills/encode-session/SKILL.md` (JSON Construction Policy,
At-Stop Mode, Lanes 1.1 and 1.5, Phase Final, Phase Final.5, the Concurrency Note,
Return Protocol) and from `core/config/encode-session-lanes/full-pass.md` (Lane 5.1). Most paragraphs below moved here verbatim on 2026-11-28 and
2026-11-29 (g-386-06), so that the skill fits its 65,536 B injection
ceiling (`core/config/hot-path-budget.yaml`, set `on-demand-skills`). A skill over
that ceiling reaches the model truncated, and this one's tail holds Phase Final.5,
the Chaining list and the Return Protocol.

## Why the JSON Construction Policy forbids invented scratch dirs

The 2026-05-20 incident that motivated this policy: alpha session
materialized 8 JSON payloads under `PROJECT_ROOT/.scratch-encode-session/`,
applied all 8 successfully, then exited without cleanup. All payloads
were correct; the only failure was the scratch-location choice.

## Why Phase Final checks the repo root and reconciles its Proposals block

Root-cruft check. Field incident 2026-08-26 (a client deployment): a session left
temp_*/list_* ground-truth scripts at PROJECT_ROOT and the encode pass ended
without noticing them.

Proposals reconciliation. A proposals entry contradicting the run's own output is
itself the defect (field incident 2026-08-26, a client deployment: a tree node
listed as a pending proposal minutes after its ENCODED line printed).

## Why the terminal call resets assistant_turn_count

Why the reset: `/respond` Step 7.6 increments this slot on
every substantive assistant-mode turn and surfaces a nudge at multiples of
10. An encode-session run flushes in-flight learning to the tree, so the
counter must restart at 0 — otherwise the nudge re-fires on every
subsequent turn (10, 20, 30, ...) instead of waiting for a fresh window.

## Why Phase Final.5 exists

This is the chat-mode analogue of the loop's iteration-close
commit, and it exists because assistant mode otherwise has NO commit/push
obligation anywhere: `core/config/modes/assistant.md`, `respond/SKILL.md`,
and `stop/SKILL.md` contain zero git protocol (measured 2026-08-13/14), the
graceful-stop D6.65 push-flush runs only on the RUNNING-loop path, and
`iteration-push.sh` self-heal-commits ONLY `agents/<self>/*` churn
(g-115-2249 pathspec) — so a framework edit (`core/**`, `.claude/**`,
`CLAUDE.md`) made in assistant mode is committed by NOTHING and sits
uncommitted until a hand-sweep (measured: the g-115-6098 edit sat 01:05 →
~10:20 on 2026-08-13 until swept as 77a8bd80a; three such hand-sweeps on
08-11/12/13 are exactly this step, done manually).

## Why Final.5 step 1 sources _paths.sh

Moved verbatim from the step-1 comment on 2026-11-28 (g-386-06), when the At-Stop
Mode section needed the room:

THE `source` IS LOAD-BEARING, NOT DECORATION (measured 2026-08-19): a
bare Bash tool call has $PROJECT_ROOT UNSET, so `--repo "$PROJECT_ROOT"`
passes an EMPTY value and the script exits 1 with
"missing required flag(s): --goal-id, --title, --outcome, --repo are all
required" — naming all four flags you definitely passed. That error reads
as a broken script, and an LLM that believes it skips the commit, which
restores the exact assistant-mode gap g-115-6126 added this step to close.

## Why Lane 1.1 writes the trigger in block form

Moved verbatim from the Lane 1.1 comment on 2026-11-28 (g-386-06), when At-Stop
Mode needed the room:

BLOCK form: never a bare string, never the one-line {type: ...} dict.
T21 (tree-front-matter-sync.py) REFUSES a string trigger and silently
leaves _tree.yaml's last_updated stale — the 2026-06-04 drift incident
(node windows-maxpath-pathresolution lagged 5 months) was THIS lane
writing the string form. On a one-line dict T21 syncs the date but never
stamps it: only a block-form trigger gets `session: <SID>`, the key
tree-edit-since.py attributes by. This lane's one-line form left every
encode-session edit unstamped, so a concurrent session's stuck edit was
handed to the wrong session's Final.5 read-back (2026-09-27, g-115-8448).
If the node already carries a string or one-line trigger, replace it in
the same Edit. Lane 1.6's debt-reconciliation trigger takes the same form.
No explicit tree-update.sh --set last_updated call — the PostToolUse
hook (T21) fires on every tree-node Edit and, given the dict trigger,
atomically bumps BOTH the .md front matter AND _tree.yaml's
nodes[key].last_updated + top-level last_updated. A redundant explicit
call would just duplicate the hook's work.

## Why At-Stop Mode runs so little of the pass

`/stop <agent> --save` is the line a host types to end a served chat run, so the
pass runs at the end of every such run, unattended, inside the host's stop
reserve (600 s); past it the host interrupts the turn. The first independent
review (2026-11-28, g-386-06) found that `--quick` bounded nothing that mattered
there: Phase 1, Lanes 1.0-1.6, 2 and 3 and all of Final.5 still ran. A second
review, of this mode's first cut, found what that cut left open: the Tree
Freshness Sweep, an uncapped Lane 1.0 and node-edit path, Final.5 step 3's repair
loop, and a goal filed from chat text by Lane 1.5's relay branch. The mode keeps
what the goal names (tree notes for the research; the stop skill writes the journal
row and, since 2026-11-30, the experience row) and drops the rest, for three reasons:

- Time and spend. Each lane is model time and tool calls billed to the run's end.
  Two topics in all, each one node created or edited, bound Lanes 1.0 and 1.1.
  The Freshness Sweep (four checks over every node Lane 1.0 retrieved) is
  skipped. Phase Final's read-back reads every node this session edited, the
  pass's two among them, and re-probes a drifting one once (on a local backend
  each reads IN-SYNC with no wait). Final.5 step 3 runs once (it is own-cloud
  only and exits "n/a" on any other backend) and names what it lists instead of
  repairing it until it reads OK.
- Member text. The chat's other speaker is a member, and their words reached the
  reasoning bank and guardrails (Lanes 1.2-1.3) with no person asking for it, and
  a goal through Lane 1.5's relay branch. Guardrails and reasoning-bank entries
  are read before an agent acts, by rule; a tree note or an experience row is read
  only when retrieval ranks it (retrieve.sh does return chat_session rows and tree
  nodes). So the line the mode draws lowers that risk and does not remove it, and
  nothing but the skill text enforces it. The journal writer's citation scan also
  bumps utilization counters for any rb-, guard- or tree key the summary names.
- Partial writes. `tree-add-child-node.py` registers a node in the index before
  it writes the body, so an interrupt between the two leaves an index entry with
  no file. Two nodes at most keep that window small.

Final.5 steps 1-2 (commit and push) run only where `git remote get-url origin`
succeeds. A vessel's Mind is a tarball workspace on the vessel's shared storage,
with a local backend, no git remote and no runner-claim store (the vessel recipe
states all three), so its journal, experience and tree rows persist where they are
written, and there is nothing to commit to or push to. On a git checkout with a
remote, the save's `agents/<agent>/` churn would otherwise wait for a commit that
no assistant session makes: `iteration-push.sh`'s path for a box where no loop runs
commits nothing, by design. The mode's first cut skipped steps 1-2 everywhere, on
the claim that `iteration-push.sh` self-heal-commits that churn; that holds only
where a loop runs.

The journal summary reaches `journal-append.sh` through a quoted heredoc and
`read -r`. A single-quoted argument broke on an apostrophe (one left the quote open
and lost the row; two opened an unquoted span in which a `$(...)` ran, measured by
the second review), and an instruction to write no apostrophe was the only
defence. A quoted heredoc expands nothing, `read -r` keeps one line and its
backslashes, and no command substitution is involved (bash before 5.2 parsed
`$(...)` heuristically). The closing delimiter must stand alone at the start of its
line, or the heredoc never closes: bash warns and the writer line never runs. A second
line of summary is dropped and never runs; only a line that is exactly the delimiter
would end the heredoc early and run what follows it (measured by the third review),
which is why the skill says never a newline.

Known edge, left as it is: step 1.5 of `/stop` gates on mode `assistant`, so an IDLE
agent whose mode file reads `autonomous` (left behind by a crash) saves nothing and
says nothing.

## Why Lane 1.5 at a stop keeps research the session wrote earlier

Superseded on 2026-11-30 by the next section: Lane 1.5 no longer runs at a stop. Its
lesson stands (rb-102248): key a save on what the session did, never on what a sibling
lane writes in the same pass.

Written 2026-11-29 (g-386-06, outcome 2). The mode's first cut named only research
"whose findings Lane 1.1 encoded". A session keeps what its member asks it to keep
when it is asked, during the chat, so by the stop that research is already in the
tree: Lane 1.1 finds it covered and writes nothing new for it, and a condition that
hangs on Lane 1.1 reads false. The run then stores no experience row for the research
it was asked to do, and that row is one of the three the goal names. The DEV run of
2026-11-29 failed one step earlier: its resident refused to keep what its member
asked for, because the vessel recipe's topic anchor limited every note to its topic
(the recipe's step 4.5-member-ask addresses that). Once the resident keeps the note,
this condition is the next place the row is lost, so the same fix widened it.

The At-Stop Mode bullet repeated the rule because a compaction replays only the first
~20 KB of an invoked skill (measured cuts 18,767 to 21,295 bytes, tree node
skill-replay-head-cut-after-compaction), and § 1.5 starts past the lowest cut, at
about 20.9 KB. That run's stop turn compacted during the save. That replay was
measured on the fleet's own harness; the hosted run's harness replayed nothing (next
section). The At-Stop Mode section still ends near 5.7 KB, and `test_stop_save_flag.py`
still pins it below 18,767 bytes.

## Why the stop skill writes the experience row

Written 2026-11-30 (g-386-06, the second hosted O2 run). The 11-29 fix kept the row in
Lane 1.5 and told a compacted stop turn to read § 1.5 again. On the hosted run the stop
turn loaded this skill whole (a 64,238-character tool result), and 11 s later the
context compacted at 137,283 tokens. The 28 records after the compaction (58,759
characters) never mention At-Stop, Lane 1.5 or experience-add: the hosted harness
replayed none of the skill's text, so no instruction inside it could reach the
compacted turn. That turn ran its read-back, echoed "encode-session complete" and wrote
no experience row. The journal row, which the stop skill writes before the load, landed
30 s into the ending. The 11-29 run had the same shape (the load, then a compaction 10 s
later).

So the row is written where the journal row already was. `/stop` step 1.5 b writes it
in one bash call, after the journal row and before any skill loads, through the same
quoted heredoc and `read -r` (one heredoc for the .md line, one for the JSON line). The
.md comes first because `experience-add.sh` refuses a `content_path` not on disk, and
the `grep -c` after the add is the read-back Lane 1.5 used. The condition is what the
session did (a web search or fetch, a code read, a tree note), never what a lane writes
later in the same stop (rb-102248). The model fills only the slug, in lowercase words
joined by `-`, because the writer's id pattern refuses capitals and spaces; the block
stamps the id with the UTC time (`date -u +%Y-%m-%d-%H%M%S`) and puts it where the
JSON reads `@ID@`. A date-and-slug id, the first cut's, repeats on a second save the
same day: the add path refuses a duplicate id (409 `duplicate_id`,
`mind_api/src/endpoints/experience_write.py`), the older row still makes the count read
1, and the second .md overwrites the first (found by the independent review). The .md
holds one line (what was asked, what the session found, which notes hold it) where
Lane 1.5 wrote a summary, decisions and excerpts: the stop reserve has no room for
more, and the tree notes hold the findings. At-Stop
Mode no longer runs Lane 1.5, so the stop has one writer for the row, and the no_claim
rule moved with it (keep the .md, file nothing, never retry). The .md under
`agents/<agent>/experience/` is not in git (g-399-08): a refused add relays the record
and its text instead.

`test_stop_save_flag.py` runs the block from the skill text with the writer stubbed
(the .md, then the row, then the count; a second save the same day; hostile text; a
second line) and checks the row with `experience.validate_record`.

## Why Lane 1.6's write-back can be refused with rc 9

Moved verbatim from the Concurrency Note on 2026-11-29 (g-386-06), when Lane 1.5 and
At-Stop Mode needed the room:

For Lane 1.6 specifically: the sweep does wm-read → mutate → wm-set across
multiple Bash invocations, releasing the WM advisory lock between them, so a
concurrent autonomous-loop `wm-append knowledge_debt` lands in that window.
It is no longer LOST (g-115-8667): digest Section E step 5 carries the
`--expect-update-count` CAS token, so the racing write is REFUSED with rc 9
and the sweep re-applies onto a fresh read. Follow the digest's retry — the
token alone detects the collision without resolving it. Same for
`aspirations-consolidate` Step 2.25, which routes through the same step.

## Why Lane 5.1 covers tracked files and tree nodes only

These paragraphs were Lane 5.1's comments in `core/config/encode-session-lanes/full-pass.md`,
moved here word for word on 2026-12-26, when the lane's `git status --short`, its by-eye
filter, `session-binding-read.sh` and `tree-edit-since.py --list` became one call,
`goal-framework-scope.sh --session`. "Here" and "below" mean that lane, `$sess` is the
session start the script now reads from the binding, and `git status --short` is now the
by-hand fallback when the script exits 2.

Single source of truth: working-tree (uncommitted) scope. Same reasoning
as Phase 1 — chat sessions usually have not committed yet, so any
commit-relative range would be empty.
(Corrected 2026-07-30, g-115-3539: this comment used to say the
aspirations-spark sq-018 handler uses HEAD@{1}..HEAD "because it runs
post-commit in the loop". BOTH halves were wrong — guard-1320 fires that
spark inline BEFORE state-update commits, and the range was a defect
rather than a design: it spanned iteration-push merges and attributed a
PARTNER's files to the goal. It now resolves the goal's own commits and
falls back to this same working-tree scope. See guard-2001 / rb-5942.)

world/ and meta/ are deliberately NOT listed: they are external gitignored
paths (.gitignore `/world/`, `/meta/`, `/.mind-data/`), so `git status
--short` can never report them. Listing them would look like coverage
while matching nothing — the same dead arm removed from sq-018 in
g-115-3539 (rb-5942).

WHAT COVERS THEM INSTEAD (g-115-3392): nothing here does, and nothing
here can. A convention or knowledge-tree edit made this session reaches
Lane 5 ONLY through your own in-context memory of having made it —
Phase 1 step 4's conversation-scope pass is the sole path. So the SKIP
below means "no TRACKED framework file changed", NOT "no framework-
relevant work happened": if you edited a convention or a tree node this
session and Lane 5 would have proposed a check for it, propose that
check anyway. An empty `git status` is not permission to skip.

Do NOT try to close this with `git -C "$WORLD_PATH" status` — MEASURED
and it fails SILENTLY (2026-08-02): `--show-toplevel` from
inside the world dir resolves to the PARENT repo, which has that path
ignored, so it returns 0 lines at rc=0 and reads exactly like a clean
tree. An mtime sweep is unsound for a different reason — under
own-cloud the local tree is a read-through cache, so a PARTNER's synced
edit moves local mtimes and cannot be told from your own. The mtime
sweep is only sound where an authorship filter exists: 1269/1335 (95%)
of tree nodes carry `last_update_trigger.session`, but only 6 of 66
conventions carry ANY front matter, so no such filter exists for the
conventions half.

THE TREE HALF IS NOW PROBED FOR REAL (g-115-4714). That asymmetry used
to be the reason NO probe was built here; it is now the reason the probe
is tree-ONLY. `--list` returns the nodes this session encoded, filtered
by `last_update_trigger.session` — the authorship filter that makes an
mtime sweep sound under own-cloud. It reuses the boolean detector's own
attribution function rather than reimplementing it, so the two cannot
drift apart.

rc 0 = attributable nodes on stdout, one relative path per line.
rc 1 = none. Nodes another session stamped are counted out and reported
on stderr, so a peer's synced edit cannot be read as your own.

ITS SCOPE IS TREE-ONLY AND MUST BE REPORTED THAT WAY. Conventions stay
in-context-only — there is no authorship filter to run on 6-of-66 front
matter, and none can be built from data that does not exist. Calling
this output "world/ coverage" would rebuild this lane's original defect
in a new place: a probe covering half the surface reading as coverage of
all of it. Say "tree nodes"; never "world files".

$sess = THIS session's own start (its binding), not the agent-wide WM
session_start (weeks old here: 113 nodes listed vs 7, g-115-12539).
EMPTY $sess = BLIND, NOT CLEAN (guard-1947): fall back to in-context memory.

EITHER source non-empty → continue to 5.2. A session that encoded tree
nodes but touched no tracked file is precisely the case the old
git-status-only SKIP dropped in silence.

## Why Final.5 and the NO_CLAIM branch are not mirrored into /aspirations-spark

**MIRROR ASYMMETRY — do NOT copy this step to `/aspirations-spark`.** The
header rule ("the two skills must evolve together") covers the ENCODING
lanes. This step is deliberately encode-session-ONLY: the autonomous loop
already commits at iteration-close (`iteration-commit.sh` from
state-update/iteration-close wiring) and pushes at `do_productivity_check`,
so mirroring this step into the loop path would double-commit every
iteration. The asymmetry is the fix, not an oversight. Step 3 (and Phase 1
step 1b) are likewise encode-session-ONLY: the loop already runs
MirrorWedgeProbe from the watchdog tick every iteration. The remaining gap is
the hook-level gate for chat mode (SessionStart banner / PreToolUse[Edit]
advisory on a frozen node) — tracked by g-115-8029, not by this skill.

The Lane 1.5 NO_CLAIM BRANCH (g-115-10122) is likewise NOT mirrored into
`/aspirations-spark`. That skill runs only in the reducer's loop, which holds
the runner claim by construction, so its experience add is never refused
`no_claim` and the branch would be unreachable there. A worker Body never runs
`/aspirations-spark` either: its hand-off is worker-loop Phase 3.6
`exp_capture`, a write to its own Body WM that needs no claim.

Since 2026-12-21 the branch keeps the .md and does nothing more (g-370-12512).
The two steps it replaced, running the add on the holder's box and else filing
a relay goal, were written before the holder registered relayed files itself
(g-115-11292): its iteration-push runs experience-reconcile.py --post-merge after
each integrate and adds a row for every experience .md git added since its
watermark, so a second add is refused 409 duplicate_id (rb-101613) and a relay
goal sits pending over a row that already exists. Measured 2026-12-21: four relay
goals for rows dated 2026-12-06 to 2026-12-20 (g-378-17444, g-378-18033,
g-378-19052, g-370-12474) were pending and unclaimed while all four rows read
`reconciled_by: experience-reconcile.py`. The front matter and first heading the
branch asks for are what a file-only reconcile builds the row from. Since g-399-08
the file no longer travels through git: the refused add relays the record and its
text, and the holder's daemon registers it (conventions/experience.md).

At-Stop Mode (`--quick --at-stop`) is likewise encode-session-only. It is a chat
session's last turn under a host's stop reserve, and the loop has no such turn:
`/aspirations-spark` Phase 6.5 runs once per goal, and the lanes the mode skips are
gated there, not changed, so nothing in them needs a mirror.

## Cross-references

- `core/config/rationale/session-close-push.md` — why Final.5 step 2 publishes
  through the route selector
- `core/config/rationale/proposal-mechanism-marking.md` — the PROBED/INFERRED mark
- `.claude/skills/aspirations-spark/SKILL.md` Phase 6.5 — the loop-side mirror of Lane 1
- g-115-6126 (Final.5), g-115-10122 (NO_CLAIM branch), g-115-8029 (chat-mode frozen-node gate)
- g-386-06 (At-Stop Mode; Lane 1.5 at a stop; the stop skill's experience row),
  g-115-8667 (Lane 1.6's CAS token)
- `.claude/skills/stop/SKILL.md` IDLE step 1.5 — the journal row (a) and the experience
  row (b), both written before encode-session loads
- rb-102248 — key an at-stop save on store state, not on a sibling lane's output
