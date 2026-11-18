# Rationale: the drain plan (`worker-ref-consume.sh --drain`)

Referenced from `core/scripts/worker_ref_drain.py` and the header of
`core/scripts/worker-ref-consume.sh`. Why the first slice of the one-invocation
carrier drain (g-306-506, from the g-306-284 occurrences) is a read-only PLAN
with a chained preview, and which measured facts shaped it.

## Why a plan first

The hand drain is a fixed sequence (pull, report, phantom test, merge in order,
ledger check, verify, push, retire, fresh re-read) and it dominates reducer
time: 8 of one session's last 10 closes, 12 to 15 minutes each, 31 minutes for
six tips. The errors recorded across its occurrences were ORDERING errors, not
judgment errors: a report read before the pull (stale base, guard-6051), a
verification that ran after the merge commit had already deployed daemon code
(rb-12102), a retire of a live Body (guard-3660). A plan removes the ordering
decisions and takes no judgment away, and it can be built and trusted before any
step that moves a ref exists. The apply half reuses its verdicts and stops where
it stops. Until it lands, merge, verify, push and retire stay the reader's.

## Why the preview is chained

Two tips that touch one file can conflict only after the first has merged, so a
dry run of each tip against HEAD alone passes both (g-306-284 occ255). The plan
previews tip N against an unreferenced commit that stands in for merging the
earlier MERGE tips (parents: the previous base and the tip, as the real merge
has them; occ303's recipe). `test_chained_preview_finds_a_conflict_that_exists_only_after_the_earlier_tip`
carries the control: the same second tip measured against HEAD is clean. STOP and
CARRY tips are left out of the chain, so the plan assumes they stay unmerged.

## Why one verified preview covers the real merges

The chained preview is also the thing to verify. Run the targeted tiers (or a
snapshot pair: the base against the preview) on the preview's tree ONCE, do the
real merges in plan order, then assert that `core`, `.claude`, `mind_api`,
`CLAUDE.md` and `pytest.ini` in HEAD have the SAME tree id as the preview and
that the non-agents diff between them is empty. Equal ids mean the code that
deployed is the code that was verified, so one run certifies every tip inside
it. Measured at g-306-284 occurrence 364: six tips, 38 non-agents paths (7
added, 31 modified, 0 deleted), one snapshot pair whose 127 red test ids were
identical before and after, tip-caused reds 0. Two limits. The pair covers only
the commits between its two ends (rb-8954): name the range and check each tip is
inside it. And `agents/` paths are left out of the comparison on purpose,
because the reducer's own ledger churn commits legitimately differ from the
preview. A subtree that is NOT equal has no verified counterpart, so verify it
again before the push (not observed at occurrence 364). The comparison is no longer a hand
step: the plan names the tree to verify (`planned.tree`, the last cleared tip's chained
preview) and `--drain --landed` makes the comparison, below.

## Why the landing check reads a saved plan and compares everything outside agents/

The hand protocol ended with three reads (occurrence 365's `merge-all.sh`): every audited tip is
an ancestor of HEAD, the code subtrees are OID-equal to the audited preview, and the non-agents
diff against the preview is empty. Done by hand each is a place to compare the wrong pair and
read an empty result as a pass. `--drain --landed --plan FILE` makes them one call whose three
verdicts come from git alone: LANDED AS PLANNED, NOT AS PLANNED (exit 1) and UNMEASURED (exit 2).
A read that did not complete is UNMEASURED, and an unusable plan file is UNMEASURED, never a pass
(guard-2298; rb-10878: a tool that fails but still leaves a valid-looking artifact makes the
exit code the only failure signal, so the check validates the artifact's shape as well).

It reads a SAVED plan (`--drain --save FILE`) rather than planning again, because the question is
whether HEAD holds what the plan the reader READ cleared. A fresh plan made after the merges
would describe the post-merge state, where every cleared tip has vanished from the outstanding
list and the check would pass vacuously. The plan carries its own `pre` (HEAD when planned), the
cleared and refused tips, and the tree. The file is the reducer's own scratch: nothing reads it
but this check.

**Everything outside agents/ is the gate.** agents/ is left out because the reducer's own churn
commits, and any ledger it holds at HEAD instead of taking the carrier's copy, differ from the
preview legitimately; at occurrence 365 the three held aspirations ledgers were the only agents
paths that differed. The six subtree OIDs (`CODE_PATHS`) are printed beside the verdict as the
evidence line the protocol cites, but the gate is the wider non-agents diff, so a late tip that
adds only a docs file reads as differing (verify again) and is never missed. A fix-forward
committed after the merge on a code path also reads as differing, which is the point: that code
was not in the tested tree.

**A refused tip that was merged is its own finding.** The plan's refusals (STOP, CARRY, HELD)
protect against content the reader decided not to land, and the worst of them, a ledger audit that
is not CLEARS, changes only agents/ paths, which the code comparison cannot see. So a refused tip
that is an ancestor of HEAD fails the check, unless origin/main also holds it: that tip arrived by
a pull, which is not the reader's act. If origin/main does not resolve, the tip is flagged: a false
alarm costs a read, a missed merge costs a ledger.

**Order is not asserted.** The tree that deploys is the tree that was tested; the order of the
merges only mattered for conflicts, which the chained preview and the merges themselves surface.

**What it does not do.** It does not run tests, so a green landing check says the verified tree is
the deployed tree and nothing about whether the verification was sufficient. It reads nothing
under agents/, so the ledger hole stays open: `carrier_merge_audit` printed CLEARS over a merge
that swapped two goal ids inside an aspirations line (occurrence 365, rb-100376), found only by a
per-goal compare. Holding or taking a carrier's ledger copy is still the reader's decision.
It never touches the network: `--landed` turns the fetch off, and the one remote-tracking ref it
reads (`origin/main`) is local.

## Why `--tested-tree` is on the plan as well

A tip that arrives between a verification and the merges is admitted by the same comparison, made
before the merges instead of after: `--drain --tested-tree T` says whether the planned tree has
the same content outside agents/ as the tree T that was verified (occurrence 508 admitted a fourth
tip that added only agents/ files without a second run). Unequal, unresolvable, or nothing
planned each print their own line, and an unresolvable tree is never read as equal. An
option-shaped name (leading `-`) is refused before it reaches git.

## Why every read has an UNMEASURED face

A read that failed must never read as a clean one (guard-2298). Measured on git
2.43.0 (alpha, 2026-10-05): `git merge-tree --write-tree` exits 1 for a
bad ref with NOTHING on stdout, the same rc a conflict returns, and 128 for
unrelated histories. So a conflict is claimed only when stdout opens with a tree
id. The same rule runs through the rest: a binary numstat row is None, never 0; a
ledger path past the audit cap is UNMEASURED; an unreadable `git status` or
re-track field is a STOP; an unreadable surface detector is MERGE-VERIFY-FIRST,
the safe direction (an extra verification costs minutes, an unverified deploy of
daemon code does not).

## Why merge-tree is trusted for ledger paths

`--write-tree` runs the repository's custom merge drivers: a fixture with
`*.drv merge=<driver>` returned the driver's output for that path and the plain
text merge for a control path, with the index, work tree and MERGE_HEAD untouched
(git 2.43.0, 2026-10-05). So the preview tree is what the real merge writes, and
the by-record audit over it audits the real result. rb-6101 reads "merge-tree
does NOT invoke custom merge drivers"; it was measured with the legacy
three-argument form, which does not, and it does not describe `--write-tree`.

## Why the report supplies the selection and the re-track count

TIP selection, carry state and supersession are the report's, and re-deriving
them here would be a second copy that drifts (guard-2676). The one input it did
not export was the re-track count, whose ignore test has a trap (`check-ignore -v`
also lists a path a later `!pattern` re-includes), so it gained one field,
`merge_retrack_real`, appended last under the report's -1 = UNMEASURED
convention. `FRAMEWORK_RE` is the one predicate duplicated in code; a test pins
it to the shell's.

## Why every reason is listed and the strongest decides

An AND/OR probe that reports only its first failing condition hides the shape of
the problem (guard-3644). A tip with a dirty overlap AND a daemon-surface hit
needs both fixes, so both print; the verdict is the strongest of them
(STOP > CARRY > MERGE-VERIFY-FIRST > MERGE). A conflict is judged before a
no-change preview (guard-6648).

## Why the retire candidates carry the retire gate's verdict

Reachability from origin/main answers whether the CONTENT of a ref is delivered, and says
nothing about whether a running Body still pushes to the HANDLE. Measured on the live
fleet 2026-10-06: 9 outstanding refs were reachable, so the plan listed 9 retire
candidates, and every one belonged to a Body whose heartbeat carrier was fresh. A plan
that lists them unqualified sends the reducer to `--retire` nine times to be refused nine
times, and a plan that hid the refusal would invite the `--force-retire-live` the gate
exists to make rare. So each candidate prints the gate's one line. The plan reads the gate
WITHOUT its origin reads (it stays a local, read-only plan), `--retire` re-reads
everything inside its own call and stays the authority (guard-5952), and a gate that
cannot run reads CARRY. The detail is in `worker-ref-retire-gate.md`.

## Why a fault exits 4

The landing check's exit code is its verdict (0 / 1 / 2), so a caller that branches on it can tell
a verdict from a crash only if the two never share a code, and they did. An uncaught exception
exits 1, which `landed` reads as NOT AS PLANNED; a script python cannot open exits 2, which
`landed` reads as UNMEASURED; and the shell's own refusal of `--landed` without `--plan` exited 1.
Measured (alpha, 2026-10-31, g-306-506 unit f): `plan` fed `{"refs":[1]}` raised `AttributeError`
and exited 1 with nothing on stdout. Either would have reached the reader as a finding about the
landing that nothing measured (guard-5093, guard-5430).

So `worker_ref_drain.py` answers any exception after argument parsing with `FAULT_RC = 4`: the
traceback and one `drain FAULT` line on stderr, nothing on stdout. The shell exits 4 for a missing
`--plan` and, in `--landed` and `--drain` both, for a missing `worker_ref_drain.py`, because python
reports that with exit 2 (guard-5093's own prescription: assert the target exists, reserve one
non-verdict code). 4 is the code the post-merge module (unit c, on a carrier ref when this was
written) reserves for the same purpose. The hold route (unit b, also on a carrier ref) exits 4 for a
different state, HEAD moved and then a post-merge assertion failed, so if both land as written, 4 is
mode-scoped (`--merge --hold` against `--landed`, `--drain` and `--post`) until unit (f3) settles it.

A usage error is a fault too (unit f4). argparse exits 2 after printing the usage, and 2 is UNMEASURED
in `landed` and a refusal in `plan`, so a mistyped flag read as an answer: measured, `landed --bogus`
and `landed --repo . --plan /no/such/plan.json` (an unusable plan) both exited 2 with nothing on stdout.
`_DrainParser.error()` prints the usage and a `drain FAULT: UsageError` line and exits 4. It is the one
hook argparse calls for every usage error, a sub-parser is built with the class of its parent, and
`--help` never reaches it, so `--help` still exits 0 (which is also why the `main()` handler catches
`Exception` and not `BaseException`). The shell cannot produce a usage error (it checks `--plan` itself
and passes only flags the helper declares), so this reaches a direct caller of the helper and a skew
between the two files.

Every producer of 4 in this tree, written down where the next diagnosis will look (guard-4563: a code
that several paths share loses its meaning for the next reader): `worker_ref_drain.py` `main()` (an
exception after argument parsing: a traceback and `drain FAULT: <ExceptionType>`),
`_DrainParser.error()` (`drain FAULT: UsageError`), and `worker-ref-consume.sh` (`--landed` without
`--plan`: `REFUSED`; `--landed` or `--drain` with `worker_ref_drain.py` missing: `FAULT`; `--drain --merge
--plan` (g-306-634) with no `--drain` or `--plan`, or on a call that names another mode: `REFUSED`, with a plan
that cannot be read: `drain merge REFUSED`, with `worker_ref_drain.py` missing: `FAULT`). The log line
tells them apart, because the code does not. The producers on the carrier refs (units b and c) join this
list when they reach main; unit (f3) owns that.

One limit. No input was found that crashes `landed`, because its reads are wrapped into UNMEASURED, so
its fault path is pinned by an injected exception rather than a real one.

## Cross-references

- g-306-506 (this mode), g-306-284 (the protocol it mechanizes)
- rb-6101 (merge-tree and drivers, legacy form), rb-12486 (merge-tree preflight),
  rb-12820 (snapshot-first verification), rb-12102 (daemon recycles on the merge commit),
  rb-12157 (record-level check on clean ledger merges)
- guard-3660 (an absent row is no licence to retire; the commit clock and the heartbeat
  carrier are asked by `worker_ref_retire_gate.py`, see `worker-ref-retire-gate.md`),
  guard-5718 (loop until a fresh re-read is empty; the plan's pin is for it)
- rb-100376 (carrier_merge_audit CLEARS over a goal-id swap in an aspirations line),
  rb-10878 (a failing plan tool can still leave a valid artifact), guard-5011 (assert the
  commit a merge made, not the file content a copy would have produced)
- guard-5093 (a wrapper's own failure codes must not collide with its instrument's verdict codes),
  guard-5430 (a caller must tell "blocked" from "could not run"; python's crash exit is 1)
- `core/scripts/tests/test_worker_ref_drain.py` — verdicts pinned on real git fixtures
- `core/config/rationale/worker-carrier-and-closure-evidence.md` — the carrier itself
