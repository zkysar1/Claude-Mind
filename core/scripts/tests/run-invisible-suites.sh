#!/usr/bin/env bash
# run-invisible-suites.sh — run every pytest-INVISIBLE test file in
# core/scripts/tests and report per-file pass/fail plus an aggregate verdict.
#
# TWO populations are invisible to `pytest core/scripts/tests`:
#   (1) main()-style .py files — zero pytest-collected tests: no top-level
#       `def test_`/`async def test_`, no `class Test*`, and no
#       unittest.TestCase subclass (pytest collects those whatever their
#       name). Detected dynamically below with a 1:1 bash-ERE port of
#       run-scoped-suite.py's _TOP_LEVEL_TEST ().
#   (2) shell tests — .sh files, which pytest cannot collect AT ALL. Every
#       shell test here is invisible by construction, so unlike the .py half
#       there is no shape predicate to apply: the glob IS the population.
#
# The shell half was added 2026-07-29 (). Until then 19 shell
# contract tests executed in NO automated runner, and the cost was measured,
# not theoretical: test_iteration_commit.sh sat 6-of-55 red, one of its
# assertions since 2026-05-13 (c72c5d5c6 generalized a skip message and left
# the test behind) — 77 days silent. Worse than the visible reds, its fixture
# seeded agent dirs at the repo ROOT instead of under agents/, which made the
# production namespace-filter discovery find zero agent dirs and SELF-DISABLE;
# two further tests were therefore passing VACUOUSLY, asserting a filter does
# not fire when it could never have fired at all.
#
# Why this exists (, 2026-07-16): 69 of the test files here are
# main()-style. The daemon-safe full suite (4400+ collected tests) says
# nothing about any of them, so their redness is silent until someone runs
# them by hand — observed twice in one week: the asp-257 suites sat red 3
# days masking a real NameError ( / rb-3678), and
# test_layer_d_telemetry.py was red the same way outside any aggregator
# (). This runner is the population-level counterpart of
# run-asp-257-suite.sh: enumeration is DYNAMIC (a new main()-style file is
# covered automatically; a file converted to pytest shape drops out
# automatically).
#
# Usage:
#   bash core/scripts/tests/run-invisible-suites.sh [--list | --resolve-only]
#     --list          print the enumerated invisible files (both halves) and exit
#     --resolve-only  print the bound-agent resolution verdict and exit
#   bash core/scripts/tests/run-invisible-suites.sh --files FILE [FILE ...]
#     --files         DELEGATED mode ( outcome 2): run ONLY the given
#                     files (repo-relative or absolute, .py or .sh) through the
#                     same dispatch (QUARANTINE, per-file timeout, tally). This
#                     is how run-scoped-suite.py executes selected zero-test
#                     files: pytest collects 0 tests from a main()-style file,
#                     so no pytest invocation can ever run it — this runner is
#                     the only one that can. Unlike the full-enumeration mode,
#                     an unbound --files run FAILS (exit 2): the caller asked
#                     "did these files pass?", and "I didn't run them" is not
#                     a pass, so it must not read as one (silent-signal class,
#                     guard-1760). --files does not combine with --list /
#                     --resolve-only.
#
# Exit: 0 when every file passes (or the full run SKIPs unbound), 1 when any
# fails, 0 on --list / --resolve-only, 2 on a --files setup error (no files,
# unknown path, unbound) or an unknown argument.
#
# NOTE: files run SEQUENTIALLY — several main()-style suites are
# standalone-required (rb-2078) or spawn tmp-world subprocesses that would
# interfere under parallelism. Per-file timeout bounds a hung suite.

set -uo pipefail

# Refuse an unknown first argument before anything runs (). The modes
# below each match $1 on its own, so an argument none of them knew fell through
# to the FULL run: `--help` started every invisible suite.
case "${1:-}" in
  ''|--list|--resolve-only|--files) ;;
  *) echo "ERROR: unknown argument: $1" >&2
     echo "Usage: run-invisible-suites.sh [--list | --resolve-only | --files FILE [FILE ...]]" >&2
     exit 2;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "$SCRIPT_DIR/../_paths.sh"
cd "$PROJECT_ROOT"
# _paths.sh REDEFINES SCRIPT_DIR to its own dir (core/scripts) when sourced —
# re-derive the tests dir from PROJECT_ROOT after the source. (This is why
# sibling run-asp-257-suite.sh addresses files via $CORE_ROOT, never
# $SCRIPT_DIR, after its source line.)
TESTS_DIR="$PROJECT_ROOT/core/scripts/tests"

# INCIDENT rb-2983/guard-955: pin the storage backend to local so no suite
# here can PUT to the production own-cloud S3 store. main()-style files are
# exactly the population the pytest conftest autouse pin can NEVER protect —
# this export is their only fence. Do not remove.
export STORAGE_BACKEND=local
# Same class, second flag (2026-08-18): the pytest conftest pops
# GATE_FIRINGS_SEGMENTED so hermetic tests observe the legacy gate-firings
# filename, but main()-style files never see that pop — test_layer_d_telemetry
# went red on every box the moment settings.json set the flag to 1 fleet-wide.
# Unset it here for the whole invisible half; a suite that exercises the
# segment lane sets it explicitly for itself.
unset GATE_FIRINGS_SEGMENTED
# The same unset for the two other per-box flags settings.json sets fleet-wide,
# TREE_RETRIEVAL_SPOOLED () and RETRIEVAL_TRACE_SEGMENTED (): every
# pytest conftest pops them (test_conftest_pin_parity.py). The three files in this half
# that reach retrieval passed with them set and unset (measured 2026-12-16); the unset
# keeps a later one from depending on the box.
unset TREE_RETRIEVAL_SPOOLED RETRIEVAL_TRACE_SEGMENTED
# Same class, third flag (): the pytest conftest pins the own-cloud lock
# lease off so a test that walks away from a lock leaves no renewal thread behind to
# touch the next test's row. No file in this half reaches an own-cloud backend today
# (measured against all 83 listed files); the export keeps one that does from leaking
# a renewer. A suite that exercises the lease sets it explicitly for itself.
export MIND_LOCK_LEASE_RENEW=0
# Same class, fourth flag (): the designated-minter gate. store.append()
# answers 403 designated_minter_only for a reasoning-bank / guardrails append when
# MIND_API_DESIGNATED_MINTER names another box, and the daemon reads it per request, so
# a box (or an operator) that has it in the environment turned test_jsonl_id_race.py and
# test_jsonl_id_race.sh red here (84/86 measured, the pytest half has its own pin).
# Blank is the gate's own "no designated minter" reading, and it is exported rather than
# unset because a daemon this half spawns runs _load_env_local, which only fills a
# variable that is ABSENT. A suite that exercises the gate sets it for itself.
export MIND_API_DESIGNATED_MINTER=""
# Same class, sixth pin (): the embedding index. Both pytest conftests point
# MIND_EMBEDDING_INDEX_DIR at a path that never exists (core/scripts/tests since
# , mind_api/tests since ), so a retrieve call in a test cannot read
# the box's real index and load the encoder stack inside the test process. No file in this
# half reaches the embedding channel today (0 of 87 listed files, measured 2026-12-16); the
# export keeps a future one from doing so on a box that has built the index. Unconditional,
# like the conftest pins: a suite that needs an index builds its own and sets the variable
# for itself.
export MIND_EMBEDDING_INDEX_DIR="$TESTS_DIR/_no_such_embedding_index"
# Same class, seventh pin (2026-12-16): the daemon stale-code check (). Every
# pytest conftest sets RT_STALENESS_WARNED=1 so a commit landing during a run cannot make
# a wrapper call restart a test's daemon mid-call (core/scripts/tests/conftest.py). No
# file in this half names the check; a suite that exercises it unsets it for itself.
export RT_STALENESS_WARNED=1
# Same class, eighth pin: RT_PORT_FILE names one port file and beats RT_DIR in every daemon
# client, so a run launched with it exported wrote test rows into the live stores (measured
# 2026-12-21, core/scripts/tests/conftest.py). RT_NO_AUTOSPAWN is NOT unset here, unlike in
# the conftests: test_conftest_pin_parity.py EXCEPTIONS says why.
unset RT_PORT_FILE

PER_FILE_TIMEOUT="${PER_FILE_TIMEOUT:-300}"

command -v python3 >/dev/null 2>&1 || { echo "ERROR: no python3 on PATH — _paths.sh shim not active" >&2; exit 2; }

# : strip the forked-Body identity vars before any file dispatch.
# A main()-style file launched with bare `python3 "$f"` (and a shell file with
# bare `bash "$f"`) inherits this shell's env — so a worker-Body shell carries
# its LIVE MIND_SID / BODY_WM_PATH / BODY_ROLE into every dispatched suite.
# MIND_SID is the load-bearing one: a suite that runs the real
# aspirations-claim.sh reaches _post_claim_effects -> loop-state-save.sh init,
# whose _checkpoint_path() resolves body_state_path(MIND_AGENT, ...) —
# Body-keyed at agents/<agent>/sessions/<MIND_SID>/ when a forked
# working-memory.yaml exists, else the LIVE agent-wide checkpoint either way.
# The pytest half gets the same scrub from each tree's conftest (core/scripts
# and mind_api); this runner is the delegation path (run-scoped-suite.py) that
# loads NO conftest, so it must scrub its own launch env. MIND_CHECKPOINT_PATH
# (the  test seam, loop-state-save.py) is scrubbed with the same
# shape: a suite sets it explicitly per harness, never inherits it.
unset MIND_SID BODY_WM_PATH BODY_ROLE MIND_CHECKPOINT_PATH

#  follow-up (the invisible-suite argv-strictness reds): the strip
# above removes the forked-Body identity vars, but the SUBAGENT WRITE GUARD
# (core/scripts/subagent-write-guard.py) keys its harness-context detection on
# the HARNESS session markers (ZAKCODE_SESSION / CLAUDECODE) as well as on
# MIND_SID. A worker-Body shell carries ZAKCODE_SESSION in its env; once the
# body identity is scrubbed, the guard reads "harness context + no MIND_SID"
# = unmarked harness writer and REFUSES the guarded writer wrapper (exit 3)
# BEFORE the argv parser ever runs — which is exactly the rc=3 the
# test_guardrails_update_field_argv.sh reds were hitting (got: 3, want: 2/0/1).
# The dispatched suite must not inherit that harness context (a test-fixture
# context, not a subagent context), so strip the markers too. The pytest half
# gets the same treatment via the PYTEST_CURRENT_TEST exemption in the guard;
# this runner is the no-conftest delegation path, so it must scrub its own
# launch env for BOTH halves. Unset (not restore): these are launch-context
# markers with no correct ambient value for a test dispatcher, mirroring the
# one-way pop in the conftests.
unset ZAKCODE_SESSION CLAUDECODE

# ---- Bound-agent resolution () -----------------------------------
# The production scripts these suites invoke resolve their agent via
# MIND_AGENT, which normally arrives through the PreToolUse bash-agent-inject
# hook. That hook does NOT reach backgrounded Bash calls, cron, CI, or nested
# subshells — exactly the contexts a suite runner lives in — so an unbound run
# used to fail 6 files env-shaped (RuntimeError: wm: MIND_AGENT not set) and
# print them under the new-reds header, camouflaging genuine reds. _paths.sh
# cannot help: its conf fallthrough resolves WORLD_PATH only and never exports
# MIND_AGENT. Chain (first hit wins), mirroring sibling resolvers
# (_resolve_agent_from_sid.py, recovery-gate.sh): (1) env, (2) the resident
# runner via a sole running-session-id, (3) the sole local-paths.conf on a
# single-agent box. Ambiguous/empty → the dispatch half SKIPS loudly below
# (exit 0) rather than running unbound and manufacturing reds.
# MIND_AGENTS_ROOT is a TEST-hermeticity override only (precedent:
# gates/goal_duplication.py) — production callers never set it.
AGENTS_ROOT_DIR="${MIND_AGENTS_ROOT:-$(agents_root)}"
AGENT_RESOLUTION=""
_rsids=()
_confs=()
if [ -n "${MIND_AGENT:-}" ]; then
  AGENT_RESOLUTION="env"
else
  shopt -s nullglob
  _rsids=("$AGENTS_ROOT_DIR"/*/session/running-session-id)
  _confs=("$AGENTS_ROOT_DIR"/*/local-paths.conf)
  shopt -u nullglob
  if [ ${#_rsids[@]} -eq 1 ]; then
    _d="${_rsids[0]%/session/running-session-id}"
    export MIND_AGENT="${_d##*/}"
    AGENT_RESOLUTION="running-session-id"
  elif [ ${#_confs[@]} -eq 1 ]; then
    _d="${_confs[0]%/local-paths.conf}"
    export MIND_AGENT="${_d##*/}"
    AGENT_RESOLUTION="single-conf"
  fi
fi

# Test/debug surface: print the resolution verdict and exit before any
# enumeration or dispatch. This is what the hermetic regression test drives.
if [ "${1:-}" = "--resolve-only" ]; then
  echo "agent=${MIND_AGENT:-} resolution=${AGENT_RESOLUTION:-none}"
  exit 0
fi

# ---- --files mode ( outcome 2) -----------------------------------
# Delegated run: run ONLY the given files through the same dispatch (QUARANTINE,
# per-file timeout, tally) below. This is how run-scoped-suite.py executes its
# selected zero-test files. Resolved to absolute paths here so the dispatch
# loops (which iterate the arrays) see one form. Parsing happens BEFORE the
# enumeration block, and the two mode-exclusive flags are rejected, so a
# delegated run can never print or exit on the enumerated population.
FILES_MODE=""
DELEGATED_FILES=()
if [ "${1:-}" = "--files" ]; then
  FILES_MODE=1
  if [ "$#" -lt 2 ]; then
    echo "ERROR: --files requires at least one FILE" >&2
    exit 2
  fi
  shift
  for f in "$@"; do
    case "$f" in
      --list|--resolve-only)
        echo "ERROR: --files does not combine with $f" >&2; exit 2;;
    esac
    base="${f##*/}"
    case "$f" in
      *.py)
        case "$base" in test_*) ;; *)
          echo "ERROR: --files accepts test_*.py (got $f)" >&2; exit 2;; esac;;
      *.sh)
        case "$base" in test_*|test-*) ;; *)
          echo "ERROR: --files accepts test_*.sh / test-*.sh (got $f)" >&2; exit 2;; esac;;
      *)
        echo "ERROR: --files accepts .py or .sh test files (got $f)" >&2; exit 2;;
    esac
    if [ -f "$f" ]; then
      DELEGATED_FILES+=("$(cd "$(dirname "$f")" && pwd)/${base}")
    elif [ -f "$PROJECT_ROOT/$f" ]; then
      DELEGATED_FILES+=("$PROJECT_ROOT/$f")
    else
      echo "ERROR: --files path not found: $f" >&2
      exit 2
    fi
  done
fi

# QUARANTINE — known-red files, each with a triage verdict and an open goal.
# Quarantined files are SKIPPED (listed loudly, never run) so the aggregate
# verdict stays meaningful for the healthy population. Remove a file from
# this list in the SAME commit that fixes it (its goal ID is the tracker).
# Baseline:  sweep, 2026-07-16 — 9 reds of 69.
declare -A QUARANTINE=(
  # Class A () RESOLVED 2026-07-17: all four repaired — and the sweep
  # surfaced two REAL production bugs the reds had been pointing at:
  #   (1) board.py's findings attribution subprocess (`reasoning-bank.py
  #       <family> increment`) had been a silent no-op since H2 Wave 2 removed
  #       the rb CLI (2026-05-15) — now routes via _rt.store_increment;
  #   (2) the citation regexes (board.py, board_write.py _CITE_RE,
  #       journal-append.sh) matched EXACTLY 3 digits, silently excluding
  #       every modern 4-digit ID (rb-3742, guard-1151) — now \d{3,}.
  #   test_jsonl_id_race.py — rewritten on DaemonFixture+HTTP against the
  #     daemon append allocator; the LIVE-STORE SWAP hazard is gone.
  #   test_board_source_tag_attribution.py — rewritten as an in-process unit
  #     test with stubbed _rt; daemon e2e (incl. 4-digit regression) lives in
  #     mind_api/tests/test_runtime_board_write.py.
  #   test_journal_tree_cite_scan.py — rewritten on DaemonFixture (on a
  #     .mind-data box the LIVE daemon resolves every agent to the live world
  #     before conf, so seeded confs can never sandbox it).
  #   test_all_unknown_backstop.py — agents/-relocated conf seed + env pins.
  # Class B () RESOLVED 2026-07-16: all three were harness drift.
  #   test_cross_lane_claim.py — rewritten on DaemonFixture+HTTP (cmd_claim was
  #     removed in the daemon-only migration; the endpoint owns the guard). The
  #     rewrite surfaced and fixed a REAL fixture gap: _daemon_fixture.py now
  #     pins MIND_WORLD/MIND_META (g-2297 bootstrap poisoned main()-style runs).
  #   test_distill_candidate_filters.py — sys.path insert before tree.py load.
  #   test_paths_mind_data_resolution.py — PROJECT_ROOT .parent arithmetic fix.
  # Class C () RESOLVED 2026-07-16: both were test drift, gates intact.
  #   test_remove_child_orphan_gate.py — scenario 3 converted to in-process
  #     cmd_batch (daemon-routed tree-update.sh ignored the tmp MIND_WORLD).
  #   test_fileops_corruption_guards.py — 3 allow-branch assertions repointed
  #     from the legacy .history/<file>/ layout to the Stage-2 CAS-delta store.
)

# Dynamic enumeration: main()-style = zero pytest-collected tests.
# The predicate is a 1:1 bash-ERE port of run-scoped-suite.py's
# _TOP_LEVEL_TEST ( outcome 1): the old `^def test_`-only form
# missed async defs, `class Test*` and unittest.TestCase subclasses, so it
# flagged pytest-collectable files as invisible and the old runner passed 10
# of them VACUOUSLY (rc=0, zero tests executed, measured 2026-09-27 on a fleet box
# over the 58 old false positives: 41 executed / 10 vacuous in-scope).
# ERE == PCRE for this pattern (no backrefs; [[:blank:]] == \s here), so the
# port is exact: verified 2026-09-27 against the Python predicate over all
# 1587 test files in the three pytest.ini testpaths — 0 divergences.
# nullglob: with no test_*.py matches the array stays empty (default bash
# would pass the LITERAL pattern through — the pre-fix SCRIPT_DIR clobber
# produced exactly that "FAIL test_*.py" phantom; guard-1136), and the count
# test keeps grep from reading stdin when it has no file to read.
# ONE grep for the directory (): -L prints each file with no
# matching line, in argument order, so the list is byte-identical to the old
# one-grep-per-file loop. That loop started 1,912 processes: 104 s per
# enumeration on a Windows box, 1.4 s as one grep -L. Like the Python
# predicate, grep -L leaves out a file it cannot read (and says why on stderr).
_INVIS_RE='^(async[[:blank:]]+)?def test_|^class Test|^class [A-Za-z0-9_]+\([^)]*TestCase'
shopt -s nullglob
_PY_TESTS=( "$TESTS_DIR"/test_*.py )
mapfile -t INVISIBLE < <(
  [ ${#_PY_TESTS[@]} -eq 0 ] || grep -L -E "$_INVIS_RE" "${_PY_TESTS[@]}"
)
# Shell half: BOTH separators. This directory uses test_*.sh (14) and
# test-*.sh (5) interchangeably, and globbing only the underscore form would
# leave those 5 invisible — reproducing the exact defect this runner closes,
# in the runner meant to close it. The originating goal itself said "14 shell
# tests"; the directory holds 19. Whenever this glob is edited, re-count with
#   ls core/scripts/tests/test_*.sh core/scripts/tests/test-*.sh | wc -l
# and compare against the --list total, rather than trusting either number.
# No shape predicate here (contrast the .py half): pytest cannot collect a
# .sh file at all, so every match is invisible by construction.
mapfile -t INVISIBLE_SH < <(
  for f in "$TESTS_DIR"/test_*.sh "$TESTS_DIR"/test-*.sh; do
    echo "$f"
  done | sort -u
)
shopt -u nullglob

if [ -z "${FILES_MODE:-}" ] && [ ${#INVISIBLE[@]} -eq 0 ] && [ ${#INVISIBLE_SH[@]} -eq 0 ]; then
  echo "invisible-suites: 0 pytest-invisible files — population fully pytest-collectable"
  exit 0
fi

if [ "${1:-}" = "--list" ]; then
  [ ${#INVISIBLE[@]} -gt 0 ] && printf '%s\n' "${INVISIBLE[@]##*/}"
  [ ${#INVISIBLE_SH[@]} -gt 0 ] && printf '%s\n' "${INVISIBLE_SH[@]##*/}"
  echo "── ${#INVISIBLE[@]} main()-style .py + ${#INVISIBLE_SH[@]} shell = $(( ${#INVISIBLE[@]} + ${#INVISIBLE_SH[@]} )) pytest-invisible file(s)"
  exit 0
fi

# Unresolvable binding: dispatching would re-manufacture the env-shaped reds
# this resolver exists to kill, so SKIP the whole half loudly instead. Exit 0
# is deliberate — a skip is not a failure, and the banner states the reason so
# a reader can never mistake it for coverage (rb-5650 looks-like-coverage).
# (--list above still works unbound: enumeration invokes nothing.)
if [ -z "${MIND_AGENT:-}" ]; then
  if [ -n "${FILES_MODE:-}" ]; then
    # A delegated run is a REFUSAL, not a skip ( outcome 2): the
    # caller asked "did these files pass?", and the full-enumeration skip
    # semantics below (loud banner, exit 0) would read as green through
    # run-scoped-suite.py's delegation contract. Unbound here means
    # "could not verify" — exit 2, never 0.
    echo "invisible-suites: --files REFUSED — no resolvable agent binding (g-115-4141)"
    echo "  MIND_AGENT unset; running-session-id files=${#_rsids[@]}, local-paths.conf files=${#_confs[@]} under $AGENTS_ROOT_DIR"
    echo "  A delegated run must be bound: 'did not run' must not read as pass."
    exit 2
  fi
  echo "════════════════════════════════════════"
  echo "invisible-suites: SKIPPED — no resolvable agent binding (g-115-4141)"
  echo "  MIND_AGENT unset; running-session-id files=${#_rsids[@]}, local-paths.conf files=${#_confs[@]} under $AGENTS_ROOT_DIR"
  echo "  Running ${#INVISIBLE[@]}+${#INVISIBLE_SH[@]} suites unbound would fail env-shaped, camouflaging genuine reds."
  echo "  Set MIND_AGENT=<name> to run this half."
  exit 0
fi

# Always record HOW this run was bound — an env-injected run and a self-resolved
# run are different launch contexts, and the log line is the only place that
# distinction survives.
echo "invisible-suites: agent=$MIND_AGENT resolution=$AGENT_RESOLUTION"

# --files mode: the dispatched population is the DELEGATED set, not the
# enumeration. Split it into the two existing arrays (keeping the .py vs .sh
# dispatch and the "(shell)" marker) so both loops below run it through the
# same QUARANTINE + per-file timeout + tally with no second dispatch path.
if [ -n "${FILES_MODE:-}" ]; then
  INVISIBLE=()
  INVISIBLE_SH=()
  for f in "${DELEGATED_FILES[@]}"; do
    case "$f" in
      *.py) INVISIBLE+=("$f");;
      *)    INVISIBLE_SH+=("$f");;
    esac
  done
  echo "  delegated via --files: ${#INVISIBLE[@]} .py + ${#INVISIBLE_SH[@]} shell"
fi

# Same class, fifth pin (): the META dir. _paths.sh exported the LIVE meta as
# MIND_META, META_PATH and META_DIR when it was sourced above. Most files here pin a tmp
# world and none pins a tmp meta, so one full run appended 58 history-save-telemetry rows,
# 88 changelog rows and 88 gate-firings rows to the live meta (measured 2026-11-24,
# audit-reports/). The writer-side fence in _fileops reaches only a run under
# pytest, and nothing in this half is one. Pin a per-run meta seeded with COPIES of the live
# yaml config (never links: a write through a link lands in the live file; an empty meta
# turned the three test_goal_selector_* files red for want of goal-selection-strategy.yaml)
# and remove it on exit. It sits after every exit that dispatches nothing (--list,
# --resolve-only, the unbound skip), so those create no directory. A suite that exercises a
# live meta sets it for itself.
_INVIS_LIVE_META="${META_DIR:-}"
_INVIS_META="$(mktemp -d "${TMPDIR:-/tmp}/invisible-meta-XXXXXX")" || { echo "ERROR: cannot create the per-run meta dir" >&2; exit 2; }
trap 'rm -rf "$_INVIS_META"' EXIT
trap 'exit 143' TERM HUP
trap 'exit 130' INT
_INVIS_SEEDED=0
if [ -d "$_INVIS_LIVE_META" ]; then
  for _cfg in "$_INVIS_LIVE_META"/*.yaml; do
    [ -f "$_cfg" ] && cp -p "$_cfg" "$_INVIS_META/" && _INVIS_SEEDED=$((_INVIS_SEEDED + 1))
  done
fi
# _platform.sh sets MSYS_NO_PATHCONV=1 on a Windows box, so a native python reads a bare /tmp/... as C:/tmp/...:
# hand it the C:/ form, as _platform.sh does for META_DIR itself (rb-2620). Without cygpath the path is native as is.
_INVIS_META_NATIVE="$_INVIS_META"
if command -v cygpath >/dev/null 2>&1; then _INVIS_META_NATIVE="$(cygpath -m "$_INVIS_META")"; fi
[ -n "$_INVIS_META_NATIVE" ] || { echo "ERROR: no native path for the per-run meta dir" >&2; exit 2; }
export META_DIR="$_INVIS_META_NATIVE" META_PATH="$_INVIS_META_NATIVE" MIND_META="$_INVIS_META_NATIVE"
echo "invisible-suites: meta pinned to a per-run dir, $_INVIS_SEEDED yaml config file(s) copied in; suite rows stay out of the live meta"

PASSES=0
FAILS=0
SKIPPED=0
RUNTIME_SKIPS=0
declare -a FAILED_FILES=()

for f in "${INVISIBLE[@]}"; do
  base="${f##*/}"
  if [ -n "${QUARANTINE[$base]:-}" ]; then
    SKIPPED=$((SKIPPED + 1))
    echo "QUARANTINED $base — ${QUARANTINE[$base]}"
    continue
  fi
  out=$(timeout "$PER_FILE_TIMEOUT" python3 "$f" 2>&1); rc=$?
  if [ $rc -eq 0 ]; then
    PASSES=$((PASSES + 1))
    echo "PASS $base"
  elif [ $rc -eq 77 ]; then
    # The file's own skip, as in the shell half below ().
    RUNTIME_SKIPS=$((RUNTIME_SKIPS + 1))
    echo "SKIP $base — $(printf '%s\n' "$out" | grep -m1 '^SKIP' | cut -c1-200)"
  else
    FAILS=$((FAILS + 1))
    FAILED_FILES+=("$base")
    echo "FAIL(rc=$rc) $base"
    printf '%s\n' "$out" | tail -8 | sed 's/^/    | /'
  fi
done

# ---- Shell half () -----------------------------------------------
# Ported from the reference implementation, $WORLD_PATH/scripts/run-domain-tests.sh
# ("Shell half"), which has run this shape against the domain suite since
# . Shares this runner's QUARANTINE map, tally, and FAILED_FILES so a
# shell red is reported exactly like a python red. `bash "$f"` matches the
# reference; guard-580's bare-"bash"-argv[0] prohibition is scoped to
# Windows-native Python subprocess.run(["bash",...]), not a shell script
# invoking bash, and this line is inside a shell script.
for f in "${INVISIBLE_SH[@]}"; do
  base="${f##*/}"
  if [ -n "${QUARANTINE[$base]:-}" ]; then
    SKIPPED=$((SKIPPED + 1))
    echo "QUARANTINED $base — ${QUARANTINE[$base]}"
    continue
  fi
  out=$(timeout "$PER_FILE_TIMEOUT" bash "$f" 2>&1); rc=$?
  if [ $rc -eq 0 ]; then
    PASSES=$((PASSES + 1))
    echo "PASS $base (shell)"
  elif [ $rc -eq 77 ]; then
    # exit 77 is the test's OWN skip (the autotools code): a precondition this world
    # lacks, stated on its first SKIP line. Counted apart from PASS and from
    # QUARANTINE, and never a FAIL: a daemon-quiesced deployment cannot run a
    # daemon-only test, and "did not run" must read as a skip, not as a pass ().
    RUNTIME_SKIPS=$((RUNTIME_SKIPS + 1))
    echo "SKIP $base (shell) — $(printf '%s\n' "$out" | grep -m1 '^SKIP' | cut -c1-200)"
  else
    FAILS=$((FAILS + 1))
    FAILED_FILES+=("$base")
    echo "FAIL(rc=$rc) $base (shell)"
    printf '%s\n' "$out" | tail -8 | sed 's/^/    | /'
  fi
done

echo "════════════════════════════════════════"
echo "invisible-suites: $PASSES/$((PASSES + FAILS)) files passed, $SKIPPED quarantined (open goals above)"
echo "  population: ${#INVISIBLE[@]} main()-style .py + ${#INVISIBLE_SH[@]} shell"
if [ $RUNTIME_SKIPS -gt 0 ]; then
  echo "  $RUNTIME_SKIPS file(s) SKIPPED by their own precondition (exit 77, reason above): not passed, not failed"
fi
if [ $FAILS -gt 0 ]; then
  echo "Failed files (NOT quarantined — new reds):"
  for ff in "${FAILED_FILES[@]}"; do echo "  - $ff"; done
  exit 1
fi
exit 0
