# Full-Suite Run: Reading and Pacing

Moved verbatim from `.claude/rules/run-full-suite-after-deep-code.md` on
2026-11-26; where the moved text says "this rule", it means that rule. The rule
keeps WHEN a closure owes a full run and WHICH command runs it; this file keeps
HOW to run a long suite and read what it prints, with the rule's former Advisory
Enforcement and Cross-references. Why it moved: a vessel's rule reader cuts a
rule body at 16,000 characters and that rule's body was 25,640, so a worker that
asked for the rule never saw its per-area command table and re-read the rule 65
times in a row (2026-11-26). The rule's body now fits under that cut, and the
size gate's HEAD ratchet keeps it there.

### Progress-visible invocation (g-115-1496, 2026-06-17)

> The METHOD, which is what a reader needs at the moment of use. The
> confirmations behind each item are in the rationale file; the dated per-run
> records are in `world/readings/run-full-suite-baselines.md`.
>
> **1. READ THE `VERDICT` LINE FIRST, AND LET IT DECIDE WHETHER THE NUMBERS
> ABOVE IT MEAN ANYTHING.** A run can print a fully clean-looking
> `TOTAL: N passed, 0 failed, 0 errors` over per-chunk lines that ALL read
> `0 failed`, and still be
> `VERDICT: INVALID (contended) -- this number means NOTHING`. Per-chunk lines
> cannot be trusted; the verdict can.
>
> **2. `VERDICT: GENUINE` CAN BE FALSE — and a SMALL count is more suspicious,
> not less.** The verdict is fail-safe for `INVALID` and NOT for `GENUINE`. The
> positional profile buckets by pytest's `[NN%]`, but each chunk emits its own
> 0→100%. So a cluster confined to the tail, or to one chunk, is smeared flat
> and reported GENUINE with no reason at all (g-115-4336). Apply the guard-1448@ayoai-mind
> discriminators yourself on ANY non-zero count: **bucket by CHUNK, not by
> position, and re-run the worst-hit chunk's file list SOLO.** Green solo ⇒
> environmental. Check two things before triaging anything: are the failures
> confined to one chunk, and is each assertion a LOGIC mismatch or a bare
> process rc? The chunk-09 signature's cause is FIXED (g-115-5651). A fresh
> occurrence is a REGRESSION: re-run solo and file a NEW goal.
>
> **3. `INVALID` HAS TWO CAUSES AND CLIMBING THE LADDER ONLY FIXES ONE.** The
> other is log corruption: the sync layer replaces a log file while the writer
> still holds the old one, so a long write trickles into an orphaned copy.
> RESOLVED (g-115-6409): the default log dir moved off the fleet-synced tree to
> `<tmpdir>/ayoai-suite-run-<agent>`, so you pass nothing. `--print-out-dir` and
> `--help` answer and exit on the `.sh` (they used to start a REAL run). Older
> builds: `--out` a scratch-home dir.
>
> ⚠ **The NUL-byte check is ONE-DIRECTIONAL. Any NULs ⇒ corruption; ZERO NULs is
> NOT evidence against it.** The common variant has a clean prefix, zero NULs and
> rc=0, byte-indistinguishable from a short run.
>
> ```bash
> for f in <logdir>/chunk-*.log; do n=$(tr -dc '\0' < "$f" | wc -c); \
>   [ "$n" -gt 0 ] && echo "$(basename $f): $n NUL"; done
> ```
>
> **4. THE CHUNK LADDER (8 → 12 → 16 → 20 → 24 → 28 → 32 → 36) IS A RETRY
> PROTOCOL, NOT A SETTING — AND IT IS NEVER INHERITABLE**: not from another
> agent, another box, or your own earlier run on the same machine, and it does
> not track partner count. Enter the ladder anywhere, read the VERDICT, and
> escalate only when it says to. Do not read a contended run's totals as a
> regression.
>
> **5. THE `TOTAL` LINE IS NOT A CROSS-RUN COMPARISON METRIC.** Judge by the
> FAILING FILE SET. The summary reports only `passed`, so xfail/xpass/skip sit
> silently outside it. `failed` and `errors` are the trustworthy fields; for a
> population figure use `--collect-only`.
>
> **6. `VERDICT: CLEAN` SCOPES TO THE CHUNKED PYTEST HALF ONLY.** It is not a
> whole-suite all-clear. Also `grep '^FAIL'` for the invisible (`main()`-style
> and shell) half and the domain half, which the runner reports separately.
>
> **7. WHEN THE VERDICT IS NOT CLEAN, RUN `--triage`.** It re-reads the chunk
> logs the run already wrote (no re-run) and chains position-bucket → solo
> re-run → **ownership**. Only reds that are both genuine AND unowned appear
> under FILE THESE. A red whose file, but not its test, is named by a goal lands
> in VERIFY: open it. `NOT RECORDED` in the `SCOPE` block is ignorance, never a
> pass.
>
> **8. NEVER PIPE THE RUNNER — not even a finished run.** A trailing pipe
> replaces the exit code with the pipe's (guard-1150@ayoai-mind), destroying the exit-2
> INVALID signal, and `| tail -40` discards the VERDICT line. Redirect to a file
> and Read it.
>
> **9. CHECK FOR A CONCURRENT RUN AS ITS OWN COMMAND:
> `bash core/scripts/proc-match.sh run-full-suite`.** NOT `pgrep`, which is
> absent on Windows/MSYS and has no `-a` on BSD/macOS. Its bracket idiom also
> misses a live run and matches an enclosing wrapper. Corroborate a "finished"
> reading with the log's mtime: a verdict-less tail plus a fresh mtime means
> STILL RUNNING.
>
> **10. RECORD `hostname` AND `uname -r` VERBATIM, NEVER A NICKNAME.** One
> nickname has named two different machines. A baseline you cannot attribute is
> a baseline you cannot trust.
>
> **11. BEFORE RECORDING A CROSS-BOX RED/GREEN SPLIT AS PORTABILITY, DIFF THE
> ENV.** Env-dependence reproduces cross-platform; genuine platform-dependence
> does not. That asymmetry is the whole discriminator, and it is one command.
>
> **12. RE-RUN A NAMED RED SOLO BEFORE TRIAGING FROM PROSE.** A prose red is a
> lead, not a finding. A solo re-run cannot falsify an IN-SUITE claim, because
> test-order pollution is real. One solo measurement is not a verdict either:
> repeat it before labelling anything GENUINE.
>
> **13. "PRE-EXISTING" IS NOT "TRACKED".** A failure that is not yours still
> needs an owner. Open the cited goal and confirm it names the failing TESTS; a
> shared file path is not ownership.

A long suite run has three traps that make a healthy run look hung. Know them
before you kill a run or file a false "suite hangs" blocker:

1. **Collection is silent for >50s** before the first result. "No output yet"
   in the first minute is NOT a hang.
2. **Do NOT pipe a live run through `tail`.** Pipe buffering can hold output
   until EOF (notably on Windows). Redirect to a file and Read that file directly,
   since the Read tool shows partial content mid-run. Use unbuffered flushes:
   ```
   S=agents/$MIND_AGENT/temp/scratch/$MIND_SID; mkdir -p "$S"
   STORAGE_BACKEND=local PYTHONUNBUFFERED=1 python -u -m pytest core/scripts/tests -m "not daemon_integration" \
     > "$S/suite.log" 2>&1
   ```
   It never syncs (guard-6416@ayoai-mind). `-v` gives one line per test.
3. **A backgrounded run persists — don't trust a waiter or empty task-stdout to
   say otherwise.** Set any waiter bound LONGER than the run's measured runtime.
   Never conclude "hung/killed" from a waiter timeout or empty task-stdout alone:
   Read the redirect file (`verify-before-assuming.md`). Foreground-in-one-turn is
   also fine, because the Bash tool auto-backgrounds >2min commands but keeps
   them bound to the turn.

**Sanctioned pacing for an in-turn wait: `EXTERNAL_WAIT=1` (g-115-2678).**
NEVER launch the suite with `run_in_background`. The Bash `timeout` caps at
600000ms and kills the whole tree mid-chunk, leaving a log with no VERDICT that
is byte-identical to one still running (guard-6148@ayoai-mind). Detach instead:
`nohup env MIND_AGENT=.. MIND_SID=.. STORAGE_BACKEND=local bash
core/scripts/run-full-suite.sh > LOG 2>&1 < /dev/null &`. That shape commits you
to two things. First, the `< /dev/null`: an inherited never-EOF stdin degrades
the run into zero-shaped output (guard-5140@ayoai-mind). Second, POLLING via ScheduleWakeup,
because detaching forfeits the completion notification. That polling is
schedule-wakeup-correctness Anti-pattern D (an untracked external wait), NOT the
Anti-pattern A prohibition, which covers only harness-TRACKED jobs. Never combine
the two shapes (guard-3892@ayoai-mind). **A WORKER MUST NOT DETACH: it VOIDS the run. Use
trap 3's in-turn route** (`rationale/suite-run-voided-by-loop-merge.md`).
To pace an in-turn sleep, use `EXTERNAL_WAIT=1 bash
core/scripts/interruptible-sleep.sh <seconds>`. A BARE interruptible-sleep
registers no background job, so `background-jobs.sh has-pending` returns rc=1.
Stop-hook Gate 2.6 then BLOCKs the turn-end and the loop busy-spins.
`EXTERNAL_WAIT=1` registers a Tier-A `external-wait-sleep` job, so Gate 2.6
ALLOWs the turn-end and the sleep paces its full duration. Never pace a mid-goal
external wait with a bare sleep.

A true hang is bounded by `faulthandler_timeout = 600` +
`faulthandler_exit_on_timeout = true` in `pytest.ini` (g-115-1496), but the abort
half holds ONLY where the installed pytest declares the second option
(g-115-6801). Any single test that runs past 600s dumps all-thread tracebacks.
Where the option is declared (9.1.1 measured) the process then aborts, so it fails
loud. Where it is not (7.4.4 measured) the process keeps running after the dump and
nothing ends the run: read the dump, then kill it. `pytest.ini` carries the
one-line check for a box.

### Live-Fleet Exception — chunk the run, or the result is garbage (g-115-3085, 2026-07-25)

Sibling to the rule's Live-Daemon Exception, and independent of it. Running the
whole suite in ONE process while the live fleet runs on the same Windows box
exhausts process/desktop-heap resources partway through. Spawns then fail with
**rc=3221225794 (`0xC0000142` STATUS_DLL_INIT_FAILED)**, even `git init`, and the
run reports hundreds of bogus failures that look completely real up close.

**Never conclude a regression from a large failure count without running these
two discriminators first:**

1. **Bucket failures by position in the run.** Progressive exhaustion shows
   ZERO failures early and 20%+ late. A genuine regression fails from the START,
   so an all-late profile is near-conclusive evidence of exhaustion, not code.
2. **Re-run the worst-hit file alone.** Green solo ⇒ the failures were
   environmental.

**Remedy: chunks in FRESH processes**, which `run-full-suite.sh` already does
(a single process cannot recover the handles; the manual recipe is in the
rationale). Or wait for a quiet window with the fleet stopped. Enforced by
`guard-1448@ayoai-mind`.

## Advisory Enforcement

`core/scripts/full-suite-recommender.sh` emits a banner during
`aspirations-execute` Phase 4 close (after the primary action, before
`phase_4_completed_at`). The banner lists detected file changes per
area and the recommended full-suite commands. The gate is ADVISORY
ONLY — it exits 0 unconditionally. The LLM is expected to act on the
banner BEFORE Phase 5. The posture mirrors the pre-apply consult gate
(g-115-826): a suite run is a deliberate LLM choice, not an automatic forced run
on every deep closure.

One refusal sits beside these advisories. `full-suite-imperative-gate` refuses a
worker Body's full-suite launch when git shows no framework change of the Body's
own in the checkout under test: no commit that origin/main lacks under `core/`,
`mind_api/`, `.claude/` or the suite's config files, and nothing uncommitted or
untracked there. Such a run only re-tests origin/main. For a baseline, or a change
that has already landed, put `FULL_SUITE_NO_CHANGE_OK="<why>"` in front of the
command. The predicate, its reasons and its measurement live in
`core/scripts/_full_suite_imperative.py`.

## Cross-references

- `g-115-744`, `g-115-746` — originating incident (testSymmetry regression
  shipped because closure trusted targeted-only tests).
- `g-115-858` — the Idea goal that surfaced this rule.
- `world/conventions/post-execution.md` Step 2.b.1 — sibling rule for
  product-repo pre-push build gate (fires after commit; this rule fires
  before Phase 5 verify).
- `.claude/rules/pre-completion-review.md` — re-read your own work before
  declaring done; this rule is the test-suite analog.
- `.claude/rules/verify-before-assuming.md` — "all tests pass" without
  the full-suite run is an unverified positive claim.
- `core/scripts/full-suite-recommender.sh` / `.py` — the advisory gate.
- `core/config/rationale/run-full-suite-after-deep-code.md` — the incidents and
  measurements behind every section (extracted by g-353-118).
- `world/readings/run-full-suite-baselines.md` — per-run ledger
  (box, kernel, chunk rung, VERDICT, TOTAL) extracted from this rule
  2026-08-17. The rule keeps the METHOD; the ledger keeps the EVIDENCE. Add
  run records there, never here.
