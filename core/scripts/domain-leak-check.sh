#!/usr/bin/env bash
# domain-leak-check.sh — Scan core framework files for domain-specific terms.
# Usage: bash core/scripts/domain-leak-check.sh [--verbose] [--core-only] [--ignore-case] [--hostnames] [--hostnames-only]
#
# Reads terms from core/config/domain-term-blocklist.txt (case-sensitive by
# default; --ignore-case matches case-insensitively).
#
# --ignore-case is REPORT SCOPE and is deliberately NOT the default (guard-1426,
# ). The measured lowercase gap is large -- 'roblox' alone appears in
# 41 files that the capitalised blocklist term never matched -- so flipping the
# default would turn a 238-file backlog into an instant hard failure for every
# caller including the pre-commit hook. A new case rule enters reporting first;
# blocking applies to ADDED lines only, after the backlog is filed with counts.
# Short acronym terms (S3, , NPC, jose) match more loosely under -i, which is
# the guard-2610 class -- another reason this stays opt-in until the backlog is
# triaged per term.
#
# --hostnames is REPORT SCOPE as well (, guard-1426): it adds the box-hostname
# class (the cc-NN and zc-NN series) to the scan. Hostnames are class C in
# core/config/rationale/domain-term-classes.md -- fine as dated provenance in a ledger or a
# goal note, a leak in a rule, script, convention or config prose -- and no registry lists
# them, so the class is a pattern, not a term. Every term is handed to grep -w as a BASIC
# regex, so a bracket class needs no new matcher. Opt-in, not the default: the backlog is
# filed with counts first, and blocking applies to ADDED lines only after that.
#
# --hostnames-only () is the MEASUREMENT form of --hostnames, for the hostname
# ratchet: it implies --hostnames and runs the two hostname patterns ALONE, so a reading is
# the hostname count and nothing else. It skips the blocklist and derived terms, the
# marker-misplacement audit, and the gate-log firings (the patterns are not blocklist terms,
# so a block firing under them would read to the retirement evaluator as a blocklist entry
# catching a leak). The seed scope, the hit output and the exit code are those of --hostnames,
# plus one MEASURED line naming the patterns: a gate that never heard of the flag ignores it
# and prints a clean zero, and that line is how a caller tells such a run from a clean one.
# Excludes forged skills: world/forged-skills.yaml --exclude-dir, PLUS a
# `forged: true` front-matter fallback for forged skills absent from that list
# (). Scans all if the registry is unavailable.
# Exit code: 0 = clean, 1 = leaks found.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# Paths handed to NATIVE Windows programs (py -3, git -C) use NATIVE_ROOT
# (; guard-161, guard-5509). SCRIPT_DIR and PROJECT_ROOT are MSYS
# /c/... form, which MSYS rewrites in argv -- unless the caller sourced
# _platform.sh and exported MSYS_NO_PATHCONV=1, which every loop commit's hooks
# inherit. Then Windows python opens /c/x as C:\c\x (the marker predicate never
# resolves) and `git -C /c/x` is "not a git repository", which --staged would
# read as nothing staged: a silent CLEAN. PROJECT_ROOT itself stays in MSYS form
# on purpose -- every grep hit below is parsed as path:line:text, and a
# drive-letter colon would split it at the C.
NATIVE_ROOT="$PROJECT_ROOT"
if [[ -n "${MSYSTEM:-}" ]] && command -v cygpath >/dev/null 2>&1; then
  NATIVE_ROOT="$(cygpath -m "$PROJECT_ROOT")"
fi

BLOCKLIST="$PROJECT_ROOT/core/config/domain-term-blocklist.txt"
VERBOSE=false
CORE_ONLY=false
STAGED=false
IGNORE_CASE=false
HOSTNAMES=false
HOSTNAMES_ONLY=false

for arg in "$@"; do
  case "$arg" in
    --verbose) VERBOSE=true ;;
    --core-only) CORE_ONLY=true ;;
    # --staged (): scan ONLY git-staged files (git diff --cached)
    # instead of the whole tree. Wired into core/githooks/pre-commit so the
    # advisory domain-leak check runs in ~seconds (the full-tree scan was >2min,
    # capped at 30s as a stopgap in ). Full-tree scan (no --staged)
    # stays the mode for /verify-learning + manual/CI audits.
    --staged) STAGED=true ;;
    # --ignore-case (): report-scope case-insensitive matching.
    --ignore-case) IGNORE_CASE=true ;;
    # --hostnames (): report-scope box-hostname class, see the header.
    --hostnames) HOSTNAMES=true ;;
    # --hostnames-only (): the hostname patterns alone, for the ratchet.
    --hostnames-only) HOSTNAMES=true; HOSTNAMES_ONLY=true ;;
  esac
done

if [[ ! -f "$BLOCKLIST" ]]; then
  echo "ERROR: Blocklist not found: $BLOCKLIST" >&2
  exit 2
fi

# --- Exemption-marker predicate (, guard-6989) ---
# Resolved ONCE per run from the single source of truth, then reused with
# `grep -qE "$MARKER_RX"` at every marker test below. Never per file: one
# interpreter spawn per run, not one per candidate.
#
# The marker must OPEN A COMMENT to claim the exemption. The old test here was
# `grep -q "domain-leak-exempt:"` -- an UNANCHORED SUBSTRING -- so any file that
# merely DISCUSSED the marker in prose exempted itself from every blocklist term,
# silently and unauditably. Found 2026-09-18 by a planted positive control that
# refused to go red.
#
# FAIL LOUD, NEVER FALL BACK. An empty $MARKER_RX would make `grep -qE ""` match
# EVERY file, exempting the entire tree -- the worst possible direction for this
# particular failure -- so an unresolvable predicate is a hard error, not a
# degraded mode (communication-clarity.md rule 5).
MARKER_RX="$($PYLAUNCH "$NATIVE_ROOT/core/scripts/_domain_leak_marker.py" --print-ere 2>/dev/null || true)"
if [[ -z "$MARKER_RX" ]]; then
  echo "ERROR: cannot resolve the exemption-marker predicate from $SCRIPT_DIR/_domain_leak_marker.py" >&2
  echo "       Refusing to scan: an empty pattern would exempt every file." >&2
  exit 2
fi

# --- Build forged-skill exclusion list from world/forged-skills.yaml ---
# Single source of truth. If unavailable, scans everything (fail open).
EXCLUDE_ARGS=()
# Parallel plain-name list of the same forged skills. --exclude-dir (in
# EXCLUDE_ARGS) only applies to recursive grep; --staged mode greps an explicit
# file list, so it filters forged-skill files by name from this list instead.
FORGED_NAMES=()

if [[ -f "$SCRIPT_DIR/_paths.sh" ]]; then
  # shellcheck disable=SC1091
  source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
  FORGED="${WORLD_DIR:-}/forged-skills.yaml"
  if [[ -f "$FORGED" ]]; then
    # Skills are YAML keys at 2-space indent under 'skills:' (e.g., "  access-efs-data:")
    # CRLF-tolerant (, restoring the never-committed  fix): world/
    # forged-skills.yaml is synced through own-cloud from Windows boxes and carries CRLF
    # terminators. `s/\r$//` MUST run BEFORE the trailing-colon anchor `s/: *$//`, else the
    # `\r` sits between the colon and end-of-line so `: *$` never matches — every skill name
    # extracts as "name:\r", the --exclude-dir args miss the real dirs, and forged skills are
    # scanned (false leak noise). Verified on cc-04: 15/15 names broken pre-fix, 0 post-fix.
    while IFS= read -r skill_name; do
      [[ -n "$skill_name" ]] && { EXCLUDE_ARGS+=("--exclude-dir=$skill_name"); FORGED_NAMES+=("$skill_name"); }
    done < <(sed -n '/^skills:/,/^[^ ]/{ /^  [a-z]/{ s/\r$//; s/: *$//; s/^ *//; p; } }' "$FORGED")
  fi
fi

# --- Scan directories ---
SCAN_DIRS=(
  "$PROJECT_ROOT/core/config"
  "$PROJECT_ROOT/core/scripts"
  "$PROJECT_ROOT/.claude/rules"
)

if [[ "$CORE_ONLY" == false ]]; then
  SCAN_DIRS+=("$PROJECT_ROOT/.claude/skills")
  # mind_api/ is part of the publishable framework (Phase 3.2 of
  # publication-cleanup-plan.md). Scan src/ and tests/ — skip docs/
  # (development-history is excluded from seed anyway) and state/ (runtime).
  [[ -d "$PROJECT_ROOT/mind_api/src" ]] && SCAN_DIRS+=("$PROJECT_ROOT/mind_api/src")
  [[ -d "$PROJECT_ROOT/mind_api/tests" ]] && SCAN_DIRS+=("$PROJECT_ROOT/mind_api/tests")
fi

# --- Staged-files mode () ---
# Build the absolute-path list of git-staged files that fall within SCAN_DIRS
# scope, have a scannable extension, and are NOT under a forged-skill dir. The
# per-term loop below greps THIS list (per dir) instead of recursing the whole
# tree — the whole point of --staged (pre-commit hot-path speed). No staged
# in-scope file => nothing this commit could leak => CLEAN exit.
STAGED_FILES=()
if [[ "$STAGED" == true ]]; then
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    case "$f" in *.md|*.yaml|*.yml|*.sh|*.py|*.txt) ;; *) continue ;; esac
    abs="$PROJECT_ROOT/$f"
    [[ -f "$abs" ]] || continue   # skip staged deletes / renames-away
    in_scope=false
    for d in "${SCAN_DIRS[@]}"; do [[ "$abs" == "$d"/* ]] && { in_scope=true; break; }; done
    [[ "$in_scope" == true ]] || continue
    skip=false
    for fn in "${FORGED_NAMES[@]}"; do [[ "$f" == *".claude/skills/$fn/"* ]] && { skip=true; break; }; done
    [[ "$skip" == true ]] && continue
    STAGED_FILES+=("$abs")
  done < <(git -C "$NATIVE_ROOT" diff --cached --name-only --diff-filter=ACM 2>/dev/null || true)

  if [[ ${#STAGED_FILES[@]} -eq 0 ]]; then
    echo "CLEAN: No in-scope staged files to check (--staged mode)."
    # No noop firing here (): on own-cloud boxes one gate-firings
    # append is a whole-object S3 read-modify-write (measured 4.7-10s at 38MB /
    # 117k records) — 50x the cost of the check itself, paid on EVERY loop
    # commit (agent-state commits stage no in-scope files). The invocation
    # denominator for staged mode is the git commit count; only block/leak
    # firings carry signal. Full-tree runs keep their noop at exit-clean.
    exit 0
  fi
fi

# --- Scope: what the seed ships () ---
# This gate keeps the PUBLISHED seed domain-free, so it asks the seed engine
# what ships instead of re-deriving it: `list-includes` is the same
# resolve_include_set every plant step uses. A hit in a file the seed does not
# ship (deployment registry entries, the migrate-* one-offs, test scratch) is
# not counted, and it IS reported below on every run (guard-2529, guard-3097):
# a filter that drops rows silently reads exactly like a clean tree.
# An unresolvable include-set scopes NOTHING -- the scan runs unscoped and says
# so. Over-reporting is this gate's safe direction; a wrong scope hides a leak.
SEED_MANIFEST="$NATIVE_ROOT/core/config/seed-manifest.yaml"
SHIP_FILE="$(mktemp)"
SCOPED_OUT_FILE="$(mktemp)"
trap 'rm -f "$SHIP_FILE" "$SCOPED_OUT_FILE"' EXIT
SCOPED=false
# Two blind modes, both measured by the fresh-eyes review of . A
# Windows `py -3` writes CRLF (guard-5779), so every whole-line match below
# missed and EVERY hit was scoped out; hence the `tr`. And an EMPTY include set
# still prints one newline byte, which passed a bare non-empty test; hence a
# positive control instead: this gate ships with the seed, so a list that lacks
# it is not this repo's include-set.
if [[ -f "$SEED_MANIFEST" ]] \
   && { $PYLAUNCH "$NATIVE_ROOT/core/scripts/_seed_engine.py" list-includes --lines \
          --manifest "$SEED_MANIFEST" --source "$NATIVE_ROOT" | tr -d '\r' > "$SHIP_FILE"
        [[ "${PIPESTATUS[0]}" -eq 0 && "${PIPESTATUS[1]}" -eq 0 ]]; } \
   && grep -Fxq -- "core/scripts/domain-leak-check.sh" "$SHIP_FILE"; then
  SCOPED=true
else
  echo "WARN: could not resolve the seed include-set; scanning UNSCOPED (files the seed does not ship count too)." >&2
fi

FOUND=0

# Case flag for the two greps below (). An EMPTY array is the
# historical case-sensitive behaviour, so the default path stays byte-identical.
GREP_CASE=()
# NOT `[[ ... ]] && GREP_CASE=(-i)`: under `set -e` a false condition makes the
# && list return 1 and the script exits -- on the DEFAULT path, for every caller.
if [[ "$IGNORE_CASE" == true ]]; then GREP_CASE=(-i); fi

# The box-hostname class (), one BRE per series. ONE list, read by the term stream
# below and by the MEASURED line, so what a measurement run says it measured is what it measured.
HOSTNAME_PATTERNS=('cc-[0-9][0-9]' 'zc-[0-9][0-9]')

while IFS= read -r term; do
  # A CRLF checkout (core.autocrlf=true on Windows) leaves a CR on every line;
  # `read` keeps it, so "term\r" matched nothing and the scan printed CLEAN
  # (guard-987; measured 2026-09-24, 70 CRs in the working-tree blocklist).
  term="${term%$'\r'}"
  # Skip comments and blank lines
  [[ -z "$term" || "$term" == \#* ]] && continue

  for dir in "${SCAN_DIRS[@]}"; do
    [[ -d "$dir" ]] || continue

    # Case-sensitive, word-boundary search (blocklist specifies exact case)
    if [[ "$STAGED" == true ]]; then
      # Staged mode: grep only the staged files under THIS dir. --include /
      # --exclude-dir are recursive-only, so extension + forged-skill filtering
      # already happened when STAGED_FILES was built. No staged file under this
      # dir => skip it (nothing to scan here this commit).
      dir_targets=()
      for sf in "${STAGED_FILES[@]}"; do [[ "$sf" == "$dir"/* ]] && dir_targets+=("$sf"); done
      [[ ${#dir_targets[@]} -eq 0 ]] && continue
      # -H forces the filename prefix even for a single-file list. Without it,
      # grep omits the path when given exactly one file, which breaks EVERY
      # downstream filter below (self-ref, test-fixture, marker-honor all key on
      # the path in each hit line). Recursive -rnw always prefixes; -H makes the
      # staged single-file output shape identical. ()
      hits=$(grep -Hnw "${GREP_CASE[@]}" "$term" "${dir_targets[@]}" 2>/dev/null || true)
    else
      hits=$(grep -rnw "${GREP_CASE[@]}" "${EXCLUDE_ARGS[@]}" --include="*.md" --include="*.yaml" --include="*.yml" --include="*.sh" --include="*.py" --include="*.txt" "$term" "$dir" 2>/dev/null || true)
    fi

    if [[ -n "$hits" ]]; then
      # Filter out self-referential hits (blocklist, this script, the rule file)
      hits=$(echo "$hits" | grep -v "domain-term-blocklist.txt" | grep -v "domain-leak-check.sh" | grep -v "domain-free-examples.md" || true)
      # Test fixtures deliberately use domain tokens to exercise pattern-matching
      # (test-capability-gate.sh uses "cannot access " to lock in rb-389).
      # Skip any file whose basename starts with `test-` or `test_` — covers both
      # the test-*.sh shell convention and the Python test_*.py convention.
      hits=$(echo "$hits" | grep -vE '/test[-_][A-Za-z0-9_-]+\.(sh|py)(:|$)' || true)
      # verify-learning/SKILL.md is the meta-documentation of framework invariants
      # — it describes the blocklist/gate rules by example (same category as
      # domain-free-examples.md above).
      hits=$(echo "$hits" | grep -v "verify-learning/SKILL.md" || true)
      # Per-file opt-in: any file containing the marker `domain-leak-exempt:`
      # on any line is skipped entirely. Used by rule files that teach by
      # example (probe-before-defer.md citing /Roblox) and algorithm-
      # comment docs where literal test strings are part of the reasoning
      # (capability-gate.py explaining rb-389 means-vs-ends). Adding the
      # marker is a review gesture — future editors see the rationale inline.
      if [[ -n "$hits" ]]; then
        # grep prints a file's hits together, so each file is judged once, on its first hit.
        hits=$(echo "$hits" | { judged=""; exempt=false; shipped=true; while IFS= read -r line; do
          f="${line%%:*}"
          [[ -f "$f" ]] || { echo "$line"; continue; }
          # Skip files carrying the domain-leak-exempt: marker OR a forged: true
          # YAML front-matter key. Forged skills are exempt per
          # domain-free-examples.md Scope, but the forged-skills.yaml
          # --exclude-dir list above only covers skills registered there — a
          # skill tagged `forged: true` by seed-preflight yet absent from that
          # list (e.g. build-operator-job, tagged by 90a2961c) slips through.
          # The column-0 anchor on `^forged: true$` matches the YAML
          # front-matter key without over-suppressing prose mentions. ()
          # $MARKER_RX applies that same discipline to the exemption marker: the
          # token must OPEN A COMMENT, so a prose mention no longer suppresses
          # this file for every blocklist term (, guard-6989).
          if [[ "$f" != "$judged" ]]; then
            judged="$f"; exempt=false; shipped=true
            if grep -qE "$MARKER_RX" "$f" || grep -qE '^forged:[[:space:]]*true[[:space:]]*$' "$f"; then
              exempt=true
            elif [[ "$SCOPED" == true ]] && ! grep -Fxq -- "${f#"$PROJECT_ROOT/"}" "$SHIP_FILE"; then
              shipped=false
            fi
          fi
          [[ "$exempt" == true ]] && continue
          # Last filter, so only hits that WOULD have counted are scoped out
          # and reported (): the file is not in the seed.
          if [[ "$shipped" == false ]]; then
            echo "$line" >> "$SCOPED_OUT_FILE"
            continue
          fi
          echo "$line"
        done; })
      fi
    fi

    if [[ -n "$hits" ]]; then
      FOUND=1
      # Hoisted out of the if/else so $count is set under `set -u` regardless
      # of mode — telemetry block below references it unconditionally.
      count=$(echo "$hits" | wc -l)
      if $VERBOSE; then
        echo "=== Term: '$term' ==="
        echo "$hits"
        echo
      else
        # Use repo-relative path so multi-segment scan dirs (mind_api/src,
        # mind_api/tests) are unambiguous in output. basename "mind_api/src"
        # would be "src/" — collides with any other src/ in the tree.
        rel_dir="${dir#"$PROJECT_ROOT/"}"
        echo "LEAK: '$term' — $count hit(s) in $rel_dir/"
      fi
      # Telemetry: per-violation block firing (). One log per
      # (term, dir) pair so retirement-evaluator sees exactly which
      # blocklist entries are actually catching leaks vs which are dead
      # weight.
      # --hostnames-only is a measurement run: no firing under a pattern that is not a
      # blocklist term (). `||`, never `&&`: see the GREP_CASE note above.
      [[ "$HOSTNAMES_ONLY" == true ]] || bash "$SCRIPT_DIR/gate-log.sh" domain-leak-check block \
        --caller "domain-leak-check.sh:scan-loop" \
        --trigger "$term" \
        --extra-json "{\"decision_path\":\"leak-found\",\"dir\":\"${dir#"$PROJECT_ROOT/"}\",\"count\":$count}" \
        2>/dev/null || true
    fi
  done
done < <(
  # The static file plus the peer deployment ids derived from the registry at run time
  # (). An absent helper (a hermetic copy of this script) means the static file
  # alone, the pre-derivation behaviour; a helper that exists but FAILS is loud, then
  # falls back to the static file.
  if [[ "$HOSTNAMES_ONLY" == true ]]; then
    :   # a measurement run (): the two hostname patterns below are the whole term stream
  elif [[ -f "$SCRIPT_DIR/_domain_terms.py" ]]; then
    $PYLAUNCH "$NATIVE_ROOT/core/scripts/_domain_terms.py" "$NATIVE_ROOT" \
      || { echo "WARNING: _domain_terms.py failed; scanning the static blocklist only" >&2; cat "$BLOCKLIST"; }
  else
    echo "WARNING: _domain_terms.py missing; scanning the static blocklist only (registry ids NOT derived)" >&2
    cat "$BLOCKLIST"
  fi
  # Report scope (): the box-hostname class, one BRE per series. The leading
  # newline guards a blocklist whose last line has none; the loop skips an empty line.
  if [[ "$HOSTNAMES" == true ]]; then
    printf '\n'
    printf '%s\n' "${HOSTNAME_PATTERNS[@]}"
  fi
)

# --- Phase 5.6: Marker-misplacement scan ---
# The `domain-leak-exempt:` marker is reserved for executable code (scripts,
# tests) where domain strings are FUNCTIONAL (regex patterns, sentinels,
# fixtures) and for rule files that teach by example. It is NOT a license
# to keep domain examples in `.claude/skills/*/SKILL.md` or
# `core/config/conventions/*.md` — those should genericize examples
# (per `.claude/rules/domain-free-examples.md` § Marker Restriction).
#
# This scan is the COMPLEMENT of the marker-honor logic above:
#   - marker-honor (lines 91-97): "if a scanned file carries the marker,
#     SKIP it" — used to suppress noise from teaching-by-example files.
#   - marker-misplacement (this block): "if an over-applied location
#     carries the marker, REPORT it" — surfaces pre-existing or
#     override-introduced markers that violate the placement doctrine.
#
# Layered with the `marker-placement-gate.py` PreToolUse gate (Phase 5.7),
# which prevents NEW introductions. This scanner is the audit half.
#
# Allowlist of known-legitimate carriers in scope (mirrors ALLOWLIST in
# core/scripts/marker-placement-gate.py — keep in sync).
# Entries belong here ONLY if the file's primary purpose is to DOCUMENT the
# marker itself (literal token must appear in prose / assertions) OR the
# file contains scanner sentinel patterns that would misfire if transformed
# (seed/SKILL.md).
MISPLACEMENT_FOUND=0
ALLOWLIST=(
  ".claude/skills/seed/SKILL.md"
  ".claude/skills/verify-learning/SKILL.md"
  "core/config/conventions/learning-routing.md"
  "core/config/conventions/domain-recipe-seed-purity.md"
)

scan_misplaced_markers() {
  local scan_root="$1" pattern_glob="$2"
  local hits f rel allowlisted entry
  # set -euo pipefail is in effect at the script level. Inside this command
  # substitution, grep returns 1 on no-match — `&&` short-circuits without
  # tripping set -e, but the inner while's last-iteration status leaks out
  # as the pipeline's exit status, and the captured assignment then fails
  # under set -e. Temporarily disable set -e for the capture so a no-match
  # scan returns empty rather than killing the script.
  set +e
  # Same anchored predicate as the marker-honor site (). This scan
  # reports a marker placed where markers do not belong, so its population must
  # be files that ACTUALLY CARRY one: a file that only mentions the token in
  # prose is not a misplaced marker, and reporting it as one sends a reader to
  # look for a marker that was never there.
  hits=$(find "$scan_root" -type f -name "$pattern_glob" 2>/dev/null | while IFS= read -r f; do
    [[ -f "$f" ]] || continue
    if grep -qE "$MARKER_RX" "$f" 2>/dev/null; then
      echo "$f"
    fi
  done)
  set -e
  [[ -z "$hits" ]] && return 0
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    rel="${f#$PROJECT_ROOT/}"
    rel="${rel//\\//}"
    allowlisted=0
    for entry in "${ALLOWLIST[@]}"; do
      [[ "$rel" == "$entry" ]] && { allowlisted=1; break; }
    done
    [[ $allowlisted -eq 1 ]] && continue
    MISPLACEMENT_FOUND=1
    echo "MARKER MISPLACED: $rel"
    bash "$SCRIPT_DIR/gate-log.sh" domain-leak-check block \
      --caller "domain-leak-check.sh:marker-misplacement-scan" \
      --trigger "marker-misplaced" \
      --extra-json "{\"decision_path\":\"marker-misplaced\",\"path\":\"$rel\"}" \
      2>/dev/null || true
  done <<< "$hits"
}

# Marker-misplacement audit is a full-tree scan — skip it in --staged mode
# (the marker-placement-gate.sh PreToolUse hook already blocks new misplaced
# markers at edit time, so re-auditing the whole tree on every commit is
# redundant AND defeats --staged's hot-path speed). Full-tree runs (no
# --staged: /verify-learning, manual, CI) still perform it. --hostnames-only skips it
# too: that run measures one pattern class and reports nothing else ().
if [[ "$STAGED" == false && "$HOSTNAMES_ONLY" == false && "$CORE_ONLY" == false && -d "$PROJECT_ROOT/.claude/skills" ]]; then
  scan_misplaced_markers "$PROJECT_ROOT/.claude/skills" "SKILL.md"
fi
if [[ "$STAGED" == false && "$HOSTNAMES_ONLY" == false && -d "$PROJECT_ROOT/core/config/conventions" ]]; then
  scan_misplaced_markers "$PROJECT_ROOT/core/config/conventions" "*.md"
fi

if [[ $MISPLACEMENT_FOUND -eq 1 ]]; then
  echo
  echo "Misplaced markers in SKILL.md / conventions/ should be removed."
  echo "Genericize examples instead (use 'agent-a', 'service-x', 'the framework')."
  echo "See .claude/rules/domain-free-examples.md § 'Marker Restriction'."
  echo "Allowlist additions live in core/scripts/marker-placement-gate.py ALLOWLIST."
  FOUND=1
fi

# Measurement form (): say what was measured, before the SCOPE report so the
# verdict line stays last. See the --hostnames-only note in the header.
if [[ "$HOSTNAMES_ONLY" == true ]]; then
  echo "MEASURED: hostname patterns only: ${HOSTNAME_PATTERNS[*]}"
fi

# Scope report (): the denominator and what the scope excluded, on
# every run, clean and dirty alike. Printed before the verdict line so the
# CLEAN line stays last.
if [[ "$SCOPED" == true ]]; then
  n_ship=$(wc -l < "$SHIP_FILE" | tr -d ' ')
  if [[ -s "$SCOPED_OUT_FILE" ]]; then
    n_out=$(wc -l < "$SCOPED_OUT_FILE" | tr -d ' ')
    echo "SCOPE: the seed ships $n_ship files; $n_out hit(s) in files it does not ship were not counted:"
    cut -d: -f1 "$SCOPED_OUT_FILE" | sort | uniq -c | while read -r n f; do
      echo "  not shipped: ${f#"$PROJECT_ROOT/"} ($n hit(s))"
    done
  else
    echo "SCOPE: the seed ships $n_ship files; no hit fell outside it."
  fi
fi

if [[ $FOUND -eq 0 ]]; then
  echo "CLEAN: No domain terms found in framework files."
  # Telemetry: clean-pass noop firing () — FULL-TREE runs only
  # (). In --staged mode this fired on every clean framework
  # commit, and on own-cloud boxes one gate-firings append is a whole-object
  # S3 read-modify-write (measured 4.7-10s at 38MB) — it dominated the entire
  # pre-commit suite's latency. Staged-mode denominator = git commit count;
  # full-tree runs (/verify-learning, manual, CI) are rare and keep the noop
  # so the retirement evaluator retains invocation totals for deliberate audits.
  if [[ "$STAGED" == false && "$HOSTNAMES_ONLY" == false ]]; then
    bash "$SCRIPT_DIR/gate-log.sh" domain-leak-check noop \
      --caller "domain-leak-check.sh:exit-clean" \
      --trigger "no-leaks" \
      --extra-json '{"decision_path":"all-clean"}' \
      2>/dev/null || true
  fi
  exit 0
else
  echo
  echo "Run with --verbose for full details."
  exit 1
fi
