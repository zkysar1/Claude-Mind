#!/usr/bin/env bash
# check-no-hardcoded-secrets.sh — Refuse commits whose staged content contains
# GitHub PAT, AWS access-key, or other token-shaped strings. Gate 8 in the
# pre-commit chain (core/githooks/pre-commit).
#
# Origin: 2026-05-21. The iteration-commit hook auto-bundles dirty files into
# commits; a runbook script carrying a 33-char identifier-truncation of a
# fine-grained PAT slipped through because:
#   - L1 path-resolution-hook only catches Write/Edit/MultiEdit, not Bash
#     mkdir+heredoc creation
#   - iteration-commit.sh filters by FILENAME (.env, *.key, *.pem,
#     credentials*, secrets*) — no CONTENT scan
#   - pre-commit had four structural gates and no secret-content gate
# This script closes the third gap.
#
# Patterns scanned (≥20 chars after the type-prefix to catch real tokens AND
# identifier-truncations of them — 20 chars is enough to uniquely identify a
# token but small enough to also block short prefix references):
#   - ghp_[A-Za-z0-9]{20,}          — classic PAT
#   - github_pat_[A-Za-z0-9_]{20,}  — fine-grained PAT
#   - gho_|ghu_|ghs_|ghr_           — OAuth (user-server / server-server / refresh)
#   - AKIA[0-9A-Z]{16}              — AWS access key ID
#
# Bypass mechanisms (least-broad to most-broad):
#   1. Per-line: append `# secret-scanner: skip` to the matching source line.
#   2. Per-file: add the path to ALLOWED_PATHS in allowed_path() below.
#   3. Per-commit: ALLOW_SECRETS_IN_COMMIT="<one-line justification>" git commit ...
#      (Audited to core/logs/secret-scanner-overrides.log.)
#      STAGED MODE ONLY — see --scan-head below.
#
# Modes:
#   (default)     Scan STAGED content. This is Gate 8 of the pre-commit chain.
#   --scan-head   Scan COMMITTED content at HEAD. Audit mode, not a gate.
#   --scan-untracked  Scan the GITIGNORED surface (agents/*/temp/) by name/size
#                 SHAPE, plus a CONTENT-FREE count lane for NON-dot names. Audit
#                 mode, not a gate. The name/size lanes never read content; the
#                 content lane only ever COUNTS key-shape lines per file and
#                 prints no matched text (). Three lanes: this box's
#                 LOCAL name mirror (path, size, mode, mtime), the authoritative
#                 STORE via `backend-cat.sh list` (path only), and the local
#                 CONTENT lane (non-dot depth-1 files; per-file key-shape line
#                 counts; over-cap/binary/budget skips are named, never clean).
#   --scan-password-class  Scan COMMITTED content at HEAD for the PASSWORD class the
#                 token patterns above cannot see: a quoted literal bound to a
#                 password-named identifier or sitting beside an env lookup as its
#                 fallback, user:pass@ in a URL, Password= in a connection string.
#                 Audit mode, not a gate. The report is REDACTED (path:line,
#                 sub-class, tier, length, character classes; never a byte of the
#                 value). Exit 1 only on a LIKELY hit. See WHY --scan-password-class.
#
# WHY --scan-head EXISTS (, 2026-08-01). The default mode is
# DIFF-SCOPED: it reads the staged index and never inspects what is already
# committed. So any credential committed BEFORE this script landed (2026-05-21)
# is invisible to it permanently — the control cannot see the residue that
# predates it. Measured on a sibling deployment: an account root key sat in
# plaintext in two tracked files in current HEAD, first committed one month
# before the scanner existed, and was found by accident while pre-flighting an
# unrelated commit. This is the conditionally-active-mechanism class: the gate
# works exactly as designed and still guarantees nothing about the tree it
# guards. --scan-head closes the retroactive half; a recurring audit invokes it
# so the residue surfaces on a schedule instead of by luck.
#
# ALLOW_SECRETS_IN_COMMIT deliberately does NOT apply to --scan-head. That
# variable is a per-COMMIT bypass; honoring it in audit mode would let a stale
# exported value silence the whole audit, which is the failure this mode exists
# to prevent. The per-line and per-file bypasses DO apply in both modes.
#
# NOTE ON REMEDIATION: finding a secret in HEAD means it is also in history, and
# history keeps the value regardless of any scrub. ROTATION is the remediation;
# removing the file is hygiene, not containment.
#
# WHY --scan-password-class EXISTS, AND WHY IT IS AUDIT-ONLY, TIERED AND REDACTED
# (). Every token shape above is PREFIX-anchored, so a plaintext password
# (which carries no prefix) matches none of them in any repo this script runs in.
# The audit's own positive control was drawn from the covered set (a known token),
# so it certified the traversal and said nothing about the class it cannot see.
# This mode adds that class as a separate AUDIT rather than widening the patterns
# Gate 8 enforces:
#   - It is REPORTING scope; the blocking scope stays diff-scoped and unchanged.
#     Gate 8 is NOT armed with this class: the hook runs in this repo only, and
#     the measured instances sit in repos that have no such hook, so arming it
#     would protect the repo that needs it least.
#   - Hits are TIERED because the raw patterns are noisy. LIKELY (a rich literal
#     outside test and fixture paths) is the only tier that exits 1. possible and
#     test-path are listed and never fail the audit; placeholder is counted only.
#     A noisy secret gate gets bypassed and is worse than none, so the noise lands
#     in tiers that cannot fail the run.
#   - The report NEVER carries the matched line. Only path:line, sub-class, tier,
#     length and character-class letters leave the classifier, because the audit's
#     output is itself stored (logs, transcripts) and would re-expose the value.
#   - A built-in self-check classifies one synthetic hit per sub-class before the
#     real scan and exits 2 if any is misclassified, and a scan with zero files in
#     scope exits 2: a classifier that silently finds nothing is the failure this
#     mode exists to end.
# Rationale (WHY tiers, scope, measured false-positive rates, arming conditions): core/config/rationale/secret-scanner-password-class.md
#
# Cross-references:
#   - core/githooks/pre-commit Gate 8 — wire-up site (staged mode)
#   - core/config/conventions/secrets.md — credentials convention

set -eu

# Resolved BEFORE the cd below: a relative ${BASH_SOURCE[0]} stops pointing at
# this file once the working directory moves to the repo root. Only the
# --scan-untracked store lane reads it (to find its sibling lister).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"

# ─── Mode ─────────────────────────────────────────────────────────────────
# Parsed BEFORE the override block on purpose: the override is commit-scoped
# and must not be able to short-circuit the audit mode (see header).
MODE="staged"
case "${1:-}" in
    --scan-head)      MODE="head" ;;
    --scan-untracked) MODE="untracked" ;;
    --scan-password-class) MODE="password" ;;
    -h|--help)
        sed -n '2,49p' "$0" | sed 's/^# \{0,1\}//'
        exit 0 ;;
    "") : ;;
    *)
        echo "[secret-scanner] unknown argument: $1 (expected --scan-head, --scan-untracked, --scan-password-class, or no argument)" >&2
        exit 2 ;;
esac

# ─── --scan-untracked: the GITIGNORED surface () ────────────────
# SELF-CONTAINED AND EXITS HERE, DELIBERATELY. Everything below this block
# reads file CONTENT (git grep over blobs). This mode MUST NOT, and keeping it
# above the patterns/override/report machinery is what makes that checkable by
# reading rather than by trusting: the branch runs `find -printf` and nothing
# else, so there is no code path from here to a byte of any scanned file.
#
# WHY IT EXISTS. `--scan-head` and the staged gate both scan the GIT-TRACKED
# surface. `agents/*/temp/` is gitignored in its entirety (.gitignore
# `agents/*/temp/*`, guard-872), so both are STRUCTURALLY BLIND to it and report
# clean forever regardless of what sits there. Independently,
# temp-drain-purge.sh Lane 0 EXEMPTS dotfiles from purge — correctly, since the
# exemption protects the tracked .gitkeep and the live cadence sentinels. Two
# correct mechanisms, and nothing in between looks at untracked
# credential-shaped residue (the guard-1802 narrow-predicate shape, at fleet
# scale).
#
# WHY NAME-SHAPE AND NOT SIZE. Measured (echo, 2026-09-18): the two
# instances on the record are 342 B (.tok, bearer-token shape) and 20 B (.ea-pw,
# password shape) — and 20 B is ALSO the exact width of six benign ISO-8601
# cadence stamps on that same box. Any detector keyed on size alone must either
# miss .ea-pw or flag every cadence stamp on every box. The NAME is what
# separated them in a live population.
#
# WHY NOT A PURGE. The live dotfile population is working cadence state that
# running machinery reads; deleting it breaks cadence, and draining it writes
# scratch into the tree. This mode REPORTS. Disposition stays a human-or-agent
# decision per file.
#
# TWO NAME LANES, TWO FIELD SETS (). `agents/*/temp/` is an own-cloud
# read-through-cached surface, so a box holds only what it has materialised: the
# LOCAL lane below sees a per-box subset (the goal record measured 17 of 187 on
# one box, 9%). The STORE lane enumerates the authoritative store instead, through
# `backend-cat.sh list` and NOTHING ELSE. `list` yields entry NAMES, so the store
# lane can supply the path and no more: no size, no mode, no mtime, and a
# sub-directory cannot be told from a file. Every report says so rather than
# padding the missing fields, and the store lane has its own loop and its own
# verdict, so it can never write a default into a field the local lane's branches
# read (a size of 0 would otherwise trip EMPTY-CRED-NAME on every store name).
#
# A THIRD, CONTENT-FREE LANE for NON-DOT names (). Both name lanes
# above judge a depth-1 entry by its NAME, and `agents/*/temp/` is dominated by
# NON-dot names (measured 2026-11-16 on a fleet box: 181 dot-names judged of 25,184
# depth-1 store entries, 0.72%) — so a credential sitting in a non-dot file was
# structurally invisible. The content lane CLOSES that for THIS BOX's mirror: it
# reads content only to COUNT key-shape lines per file, prints NO matched text and
# NO part of any value, and reports judged-vs-present coverage so a below-100%
# share is stated, not hidden. It never touches the store (the store lane's list
# yields names only), never deletes, and bounds each run by per-file size cap and
# a wall-clock budget (SECRET_SCAN_UNTRACKED_MAX_BYTES / _BUDGET); files it cannot
# judge are named as SKIPPED, never folded into a clean count.
#
# Exit 0 = no credential-shaped residue, and (content lane) no non-dot file with
# key-shape lines. Exit 1 = hits (audit mode, like --scan-head — never a commit
# gate). Exit 2 = INCONCLUSIVE: the scan could not see the population it exists to
# see (nothing enumerated, the store lane was unavailable or could not read an
# agent, the store read an agent's temp as absent while THIS BOX holds entries
# under it, or the content lane judged nothing while non-dot files were present)
# and says so; it is never reported as clean.
# ALLOW_SECRETS_IN_COMMIT does not apply.
if [[ "$MODE" == "untracked" ]]; then
    # Name shapes that indicate a credential. Anchored on word-ish boundaries so
    # `.last-selector-path` does not match on "sel" and `.fe-ts` does not match
    # on "ts". Extend this list rather than loosening it: a loose pattern here
    # flags every cadence sentinel and the report stops being read.
    # `session` is deliberately NOT a bare token (): it flagged
    # .current-session-log and .notify-session-143-end.md, live cadence state,
    # which were 2 of the 7 fleet hits in the measurement. Nothing detectable is
    # lost: `token` still catches .session-token and `key` .aws-session-key.
    cred_name='(^|[.._-])(tok|tok2|token|pw|passwd|password|secret|secrets|cred|creds|credential|key|apikey|api_key|auth|bearer|cookie|jwt|pem|p12|pfx)([._-]|$)'
    hits=0
    scanned=0
    report=""
    while IFS='|' read -r path size mode mtime; do
        [[ -z "$path" ]] && continue
        scanned=$((scanned + 1))
        base="${path##*/}"
        # .gitkeep is TRACKED and is the Lane 0 exemption's own reason to exist.
        [[ "$base" == ".gitkeep" ]] && continue
        if printf '%s' "$base" | grep -qiE "$cred_name"; then
            if [[ "$size" -eq 0 ]]; then
                verdict="EMPTY-CRED-NAME"
                reason="credential-shaped NAME but ZERO bytes — holds nothing; safe to remove, and removing it stops it generating this finding forever"
            else
                verdict="CRED-SHAPED"
                reason="credential-shaped name at ${size}B — route through the secrets path (core/config/conventions/secrets.md); do NOT read, echo, or copy the value"
            fi
            hits=$((hits + 1))
            report+="  ${verdict} ${path}|${size}B|mode ${mode}|mtime ${mtime}"$'
'
            report+="      ${reason}"$'
'
        fi
    done < <(find agents/*/temp -maxdepth 1 -name '.*' -type f                   -printf '%p|%s|%m|%TY-%Tm-%Td
' 2>/dev/null | sort)

    # PER-DIR COVERAGE (, zeta leg 2026-09-20). The verdict below
    # is a PER-BOX reading of a READ-THROUGH-CACHED surface, and without this it
    # does not say so: `agents/*/temp/` materialises lazily under own-cloud, so a
    # box that has never pulled a peer's temp globs an absent or bare directory
    # and folds it into one fleet-shaped "CLEAN" sentence. Measured on a fleet box:
    # foxtrot/temp ABSENT entirely, alpha+bravo+echo at exactly 1 entry (their
    # tracked .gitkeep), zeta at 79 — so 16 of 17 scanned files were one agent's,
    # and neither named instance on this goal's record was disposable from here.
    # That is the SAME composition defect this mode was built to close, one level
    # up: a confident clean over a population the instrument never had. Emitting
    # presence + count per dir makes "peer is clean" and "peer is not here"
    # distinguishable, which is what lets a fleet claim be the union of box runs.
    # Present dirs get a row each; absent ones are named together on one line.
    # Every dir is still NAMED — summarising is not hiding, and an unnamed
    # absence is the thing this block exists to prevent.
    coverage=""
    _absent=""
    for _agent_dir in agents/*/; do
        _a="$(basename "$_agent_dir")"
        if [[ -d "${_agent_dir}temp" ]]; then
            _n=$(find "${_agent_dir}temp" -maxdepth 1 -mindepth 1 2>/dev/null | wc -l)
            coverage+="    ${_a}: present, ${_n} entr$([[ "$_n" -eq 1 ]] && echo y || echo ies)"$'\n'
        else
            _absent+="${_absent:+, }${_a}"
        fi
    done
    if [[ -n "$_absent" ]]; then
        coverage+="    NOT SCANNED HERE (no temp dir on this box — says NOTHING about their residue): ${_absent}"$'\n'
    fi

    # CONTENT LANE FOR NON-DOT NAMES (). The two lanes above judge a
    # depth-1 entry by its NAME alone, and `agents/*/temp/` is dominated by
    # NON-dot names: measured 2026-11-16 on a fleet box, 181 dot-names judged of 25,184
    # depth-1 store entries (0.72%), and the one credential-shaped residue on the
    # record (an env-file backup in a worker box's temp) was found through another
    # route, not by this audit. This lane reads CONTENT — but only ever to COUNT:
    # it prints a per-file count of key-shape lines and never a byte of a match,
    # never any part of a value. The name-shape lanes above stay exactly as they
    # were; this is additive.
    #
    # The key-shape ERE is a COPY of $patterns further down this file, which
    # --scan-untracked never reaches (this block exits first). Keep the two in
    # sync; the copy here is deliberate, not drift.
    key_patterns='(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|ghr_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})'

    # Bounds (the goal's "bound it" clause), overridable per run:
    #   SECRET_SCAN_UNTRACKED_MAX_BYTES — per-file size cap; larger files are
    #     SKIPPED and named in the report, never counted clean (default 256 KiB).
    #   SECRET_SCAN_UNTRACKED_BUDGET  — wall-clock seconds for the whole content
    #     lane; once spent, the remaining files are SKIPPED and named, and the
    #     run says so (never reported as clean).
    max_bytes="${SECRET_SCAN_UNTRACKED_MAX_BYTES:-262144}"
    budget_secs="${SECRET_SCAN_UNTRACKED_BUDGET:-120}"
    _scan_start=$(date +%s)
    content_judged=0            # non-dot files actually content-counted
    content_present=0           # non-dot depth-1 files enumerated on this box
    content_hits=0              # files whose key-shape count > 0
    content_skip_overcap=0
    content_skip_binary=0
    content_skip_error=0
    content_skip_budget=0
    content_budget_spent=""     # set to "true" once the wall-clock budget is exhausted
    content_report=""
    while IFS='|' read -r _cp _cs; do
        [[ -z "$_cp" ]] && continue
        content_present=$((content_present + 1))
        if [[ "$content_budget_spent" == true ]]; then
            content_skip_budget=$((content_skip_budget + 1))
            continue
        fi
        if [[ $(date +%s) -ge $((_scan_start + budget_secs)) ]]; then
            content_budget_spent=true
            content_skip_budget=$((content_skip_budget + 1))
            continue
        fi
        if [[ "$_cs" -gt "$max_bytes" ]]; then
            content_skip_overcap=$((content_skip_overcap + 1))
            content_report+="  SKIP-OVER-CAP ${_cp}|${_cs}B|over the ${max_bytes}B cap — NOT judged, not clean"$'\n'
            continue
        fi
        if [[ "$_cs" -eq 0 ]]; then
            # An empty file holds no line, key-shaped or otherwise.
            content_judged=$((content_judged + 1))
            continue
        fi
        # grep -Iq '' : exit 1 on a binary file, 0 on text. No content is printed.
        if ! grep -Iq '' "$_cp" 2>/dev/null; then
            content_skip_binary=$((content_skip_binary + 1))
            content_report+="  SKIP-BINARY ${_cp}|${_cs}B|binary — NOT judged, not clean"$'\n'
            continue
        fi
        # grep -c prints a COUNT and nothing else — the matched line never
        # reaches stdout. rc 0 = matches, 1 = none, >=2 = read error.
        _cc=$(grep -c -I -E "$key_patterns" "$_cp" 2>/dev/null) || _grc=$?
        _grc=${_grc:-0}
        if [[ "$_grc" -ge 2 ]]; then
            content_skip_error=$((content_skip_error + 1))
            content_report+="  SKIP-ERROR ${_cp}|read error (rc=${_grc}) — NOT judged, not clean"$'\n'
            continue
        fi
        content_judged=$((content_judged + 1))
        if [[ "$_cc" -gt 0 ]]; then
            content_hits=$((content_hits + 1))
            content_report+="  KEY-SHAPES ${_cp}|${_cc} key-shape line(s) — COUNT ONLY, matched text never printed"$'\n'
        fi
    done < <(find agents/*/temp -maxdepth 1 -type f ! -name '.*' -printf '%p|%s\n' 2>/dev/null | sort)

    # STORE LANE (). The authoritative store, enumerated through the
    # sibling lister's `list` subcommand and NOTHING ELSE: `list` returns entry
    # NAMES, so there is no code path from here to a byte of any scanned file, and
    # no size, mode or mtime exists to report. The agent dirs come from
    # `list agents`; each one's depth-1 names from `list agents/<a>/temp`. A name
    # is judged on its SHAPE alone by the same cred_name predicate as the local
    # lane, so a hit is a CANDIDATE, never a confirmed exposure (guard-6993).
    #
    # The lister exits 1 both for "empty or absent" (a normal answer: most agent
    # dirs hold no temp subtree) and for any uncaught error, so rc alone cannot
    # tell a real absence from a failed listing. Its own message can, and stderr is
    # read for it: an absence is NAMED on its own line, a failure is NAMED as
    # unreadable and makes the run INCONCLUSIVE. Neither is folded into a count.
    store_lister="$SCRIPT_DIR/backend-cat.sh"
    store_state="ok"
    store_why=""
    store_scanned=0
    store_hits=0
    store_dirs=0
    store_rows=""
    store_absent=""
    store_unreadable=""
    store_blind=""
    store_read=""
    store_report=""
    store_agents=""
    store_nondot=0              # non-dot depth-1 names the store lane enumerated ()
    store_nondot_readable=0     # of those, how many are readable on THIS box's mirror for the content lane
    store_err="$(mktemp 2>/dev/null)" || store_err=""
    trap 'rm -f "$store_err"' EXIT
    _store_list() {
        local _rc=0
        _sl="$(bash "$store_lister" list "$1" 2>"${store_err:-/dev/null}")" || _rc=$?
        # On Windows the lister's print() ends each name with CRLF. A kept CR turns
        # every agents/<name>/temp lookup into an "absent" (, guard-5779).
        _sl="${_sl//$'\r'/}"
        return "$_rc"
    }
    # The stderr twin of the strip above: the first stderr line of the last listing,
    # CR removed. `read -r` keeps the CR of a Windows lister's CRLF stderr, and it
    # then rode inside the INCONCLUSIVE text (, B5).
    _first_err_line() {
        _err_line=""
        [[ -n "$store_err" ]] && { IFS= read -r _err_line < "$store_err" || true; }
        _err_line="${_err_line//$'\r'/}"
    }
    # Does THIS BOX hold anything under agents/<a>/temp besides the tracked .gitkeep?
    # The cross-check for a store listing that read the same agent as absent
    # (, B4): absent there and populated here means one of the two views is
    # wrong. Bare agent names only; the store listing also carries stray top-level files.
    _local_temp_populated() {
        [[ -n "$1" && "$1" != */* && "$1" != . && "$1" != .. ]] || return 1
        [[ -d "agents/$1/temp" ]] || return 1
        [[ -n "$(find "agents/$1/temp" -maxdepth 1 -mindepth 1 ! -name .gitkeep -print -quit 2>/dev/null)" ]]
    }
    _err_line=""
    if [[ ! -f "$store_lister" ]]; then
        store_state="unavailable"
        store_why="lister not found: ${store_lister}"
    elif ! _store_list agents || [[ -z "$_sl" ]]; then
        _first_err_line
        store_state="unavailable"
        store_why="'backend-cat.sh list agents' failed or returned nothing${_err_line:+ (${_err_line:0:160})}"
    else
        store_agents="$_sl"
    fi
    if [[ "$store_state" == "ok" ]]; then
        while IFS= read -r _sa; do
            [[ -z "$_sa" ]] && continue
            if ! _store_list "agents/${_sa}/temp"; then
                if [[ -n "$store_err" ]] && grep -q "backend-cat: empty or absent" "$store_err" 2>/dev/null; then
                    store_absent+="${store_absent:+, }${_sa}"
                    # Absent in the store while populated on this box: one of the two views is
                    # wrong, and which one cannot be told from here (, B4).
                    if _local_temp_populated "$_sa"; then store_blind+="${store_blind:+, }${_sa}"; fi
                else
                    _first_err_line
                    store_unreadable+="${store_unreadable:+; }${_sa} (${_err_line:0:120}${_err_line:+ }rc!=0, no absence message)"
                fi
                continue
            fi
            _sd="$(printf '%s\n' "$_sl" | grep '^\.' || true)"
            _st=$(printf '%s\n' "$_sl" | grep -c . || true)
            _sn=$(printf '%s\n' "$_sd" | grep -c . || true)
            # NON-DOT COVERAGE (): the store lane can only ever see
            # NAMES, so it reports how many non-dot depth-1 names exist and how
            # many of them are readable on THIS box's mirror for the content lane
            # above. It never claims a content count for a name it cannot read.
            _nd=0
            _ndr=0
            while IFS= read -r _nn; do
                [[ -z "$_nn" ]] && continue
                _nd=$((_nd + 1))
                [[ -f "agents/${_sa}/temp/${_nn}" ]] && _ndr=$((_ndr + 1))
            done <<< "$(printf '%s\n' "$_sl" | grep -v '^\.' || true)"
            store_nondot=$((store_nondot + _nd))
            store_nondot_readable=$((store_nondot_readable + _ndr))
            store_dirs=$((store_dirs + 1))
            store_read+="${store_read:+, }${_sa}"
            store_scanned=$((store_scanned + _sn))
            store_rows+="    ${_sa}: ${_sn} dot-name(s) of ${_st} depth-1 entr$([[ "$_st" -eq 1 ]] && echo y || echo ies); ${_nd} non-dot name(s), ${_ndr} readable on this box for the content lane"$'\n'
            while IFS= read -r _dn; do
                [[ -z "$_dn" || "$_dn" == ".gitkeep" ]] && continue
                if printf '%s' "$_dn" | grep -qiE "$cred_name"; then
                    store_hits=$((store_hits + 1))
                    store_report+="  CRED-SHAPED agents/${_sa}/temp/${_dn}|path only (store lane)"$'\n'
                    store_report+="      credential-shaped NAME in the authoritative store: a CANDIDATE judged on name alone, and it may be a directory — disposition from content-free evidence only; do NOT read, echo, or copy the value; a local rm clears neither copy (guard-6870)"$'\n'
                fi
            done <<< "$_sd"
        done <<< "$store_agents"
    fi

    case "${STORAGE_BACKEND:-}" in
        "")                store_backend="not identified (STORAGE_BACKEND is unset in this shell; the lister resolves its own)" ;;
        local|local-files) store_backend="${STORAGE_BACKEND} — the store IS this box's filesystem, so both lanes describe the same files" ;;
        *)                 store_backend="${STORAGE_BACKEND}" ;;
    esac

    # ANTI-VACUITY. "no credential-shaped residue" is satisfied perfectly by a
    # scan that enumerated NOTHING — a moved temp root, a renamed agents dir, or
    # a find that errored all produce the identical clean exit. A population of
    # zero is a BROKEN SCAN here, not a clean one (guard-2298). Applied to the
    # UNION of the lanes: a box that materialised no temp dotfiles can still scan
    # the fleet through the store lane, but nothing enumerated in EITHER lane is
    # broken, and so is a store lane that answered and listed no dot-name at all.
    if [[ "$scanned" -eq 0 && "$store_scanned" -eq 0 ]]; then
        echo "[secret-scanner] --scan-untracked FOUND NO DOTFILES AT ALL, in either lane (local agents/*/temp/, or the authoritative store)." >&2
        echo "  That is a broken scan, not a clean one: every agent dir carries a tracked" >&2
        echo "  .gitkeep, so a live local tree always enumerates at least one file. Check the" >&2
        echo "  temp root, AGENTS_PARENT_DIR and the store lane before reading this as an all-clear." >&2
        [[ "$store_state" == "ok" ]] || echo "  Store lane: unavailable (${store_why})." >&2
        exit 2
    fi

    total_hits=$((hits + store_hits))
    content_total=$((content_hits + total_hits))
    inconclusive=""
    if [[ "$store_state" != "ok" ]]; then
        inconclusive="the store lane was unavailable (${store_why})"
    elif [[ -n "$store_unreadable" ]]; then
        inconclusive="the store lane could not read: ${store_unreadable}"
    elif [[ -n "$store_blind" ]]; then
        inconclusive="the store lane read no entries under temp for ${store_blind}, yet this box holds entries there — the store listing is blind to them or behind this box, so the fleet view is incomplete"
    elif [[ "$store_scanned" -eq 0 ]]; then
        inconclusive="the store lane read ${store_dirs} agent temp dir(s) and found no dot-name in any of them — either none exist or the listing is blind to them"
    fi

    # CONTENT-LANE VACUITY (, outcome 1): the content lane is the only
    # instrument that can see a credential in a NON-dot name, so "it judged nothing
    # while non-dot files were present" is a blind instrument, never a clean result.
    # Appended after the store clauses so a store-driven inconclusive is not
    # overwritten; both are still surfaced through the same INCONCLUSIVE path.
    if [[ "$content_present" -gt 0 && "$content_judged" -eq 0 ]]; then
        _cv="the content lane judged 0 of ${content_present} non-dot depth-1 file(s) on this box — it saw the population and could not read any of it"
        inconclusive="${inconclusive:+${inconclusive}; }${_cv}"
    fi

    # The report body, built once for every outcome. The FIELDS block is the
    # point of the two-lane layout: each lane states what it can supply, so the
    # path-only store lane is never read as if it carried size, mode and mtime.
    # Basis for the two field sets:  (the lister returns bare entry names;
    # the local lane find call supplies size, mode and mtime).
    body="  Fields per surface (a lane never degrades silently into the other's shape):"$'\n'
    body+="    local lane : path, size, mode, mtime  (find -printf on THIS BOX's materialised mirror)"$'\n'
    body+="    store lane : path ONLY  (backend-cat.sh list returns entry names: no size, no mode, no mtime, and a directory cannot be told from a file)"$'\n'
    body+="  Local lane — THIS BOX's mirror only (agents/*/temp/ is a read-through cache): ${scanned} dotfile(s)"$'\n'
    body+="$coverage"
    # CONTENT-LANE COVERAGE (, outcome 2): judged-versus-present is
    # read off THIS line, per lane. A share below 100% is the run saying so, not
    # a silent gap: every skipped file is named in the report above the verdict.
    _content_skip_total=$((content_skip_overcap + content_skip_binary + content_skip_error + content_skip_budget))
    body+="  Content lane (non-dot names, THIS BOX's mirror): judged ${content_judged} of ${content_present} depth-1 file(s); key-shape files ${content_hits}; skipped ${_content_skip_total} (over-cap ${content_skip_overcap}, binary ${content_skip_binary}, read-error ${content_skip_error}, budget ${content_skip_budget}${content_budget_spent:+ }${content_budget_spent:+BUDGET SPENT — the remainder was NOT judged})"$'\n'
    if [[ "$store_state" == "ok" ]]; then
        body+="  Store lane — authoritative store (backend: ${store_backend}): ${store_scanned} dot-name(s) across ${store_dirs} agent temp dir(s)"$'\n'
        body+="$store_rows"
        body+="  Store-lane non-dot coverage: ${store_nondot} non-dot depth-1 name(s) enumerated across the store; ${store_nondot_readable} readable on this box for the content lane (the rest exist in the store but were NOT content-judged here)"$'\n'
        if [[ -n "$store_absent" ]]; then
            body+="    NO ENTRIES UNDER temp IN THE STORE (absent or empty — says NOTHING about their residue): ${store_absent}"$'\n'
        fi
        if [[ -n "$store_blind" ]]; then
            body+="    STORE READ NOTHING BUT THIS BOX HOLDS ENTRIES (blind or behind — their store-side residue was NOT scanned): ${store_blind}"$'\n'
        fi
        if [[ -n "$store_unreadable" ]]; then
            body+="    UNREADABLE (a listing ERROR, not an absence — their residue was NOT scanned): ${store_unreadable}"$'\n'
        fi
        if [[ "$store_scanned" -gt 0 ]]; then
            body+="  Fleet vs box: the store lane saw ${store_scanned} dot-name(s); this box's local lane scanned ${scanned} ($((scanned * 100 / store_scanned))% of that figure)"$'\n'
        fi
    else
        body+="  Store lane — UNAVAILABLE (${store_why}): the fleet population was NOT scanned; this run covers THIS BOX only."$'\n'
    fi

    if [[ "$content_total" -gt 0 ]]; then
        echo "[secret-scanner] --scan-untracked: ${content_total} hit(s) — ${total_hits} credential-shaped by name (local lane ${hits} of ${scanned}, store lane ${store_hits} of ${store_scanned} dot-name(s)) + ${content_hits} non-dot file(s) with key-shape lines (content lane, counted not shown)"
        printf '%s' "$body"
        printf '%s' "$report"
        printf '%s' "$store_report"
        printf '%s' "$content_report"
        echo "  NOTE: the NAME lanes report names and metadata only; the CONTENT lane reads"
        echo "        content only to COUNT key-shape lines and prints no matched text,"
        echo "        no part of any value (g-115-15327)."
        echo "  NOTE: the local lane is this box's view only. agents/<agent>/temp/ is nominally"
        echo "        fleet-synced (guard-3422) but the synced view is NOT uniform per box"
        echo "        (measured g-115-9947): a file present here can be absent on a peer and"
        echo "        vice versa, so a clean LOCAL lane does not clear the fleet. The store"
        echo "        lane is the fleet view, by name."
        exit 1
    fi

    if [[ -n "$inconclusive" ]]; then
        echo "[secret-scanner] --scan-untracked INCONCLUSIVE: ${inconclusive}. This is NOT a clean result." >&2
        printf '%s' "$body"
        printf '%s' "$content_report"
        exit 2
    fi

    echo "[secret-scanner] --scan-untracked CLEAN: ${store_scanned} dot-name(s) in the authoritative store across ${store_dirs} agent temp dir(s) (${store_read}) and ${scanned} on THIS BOX's mirror, none credential-shaped by name; content lane judged ${content_judged} of ${content_present} non-dot file(s) with no key-shape lines."
    printf '%s' "$body"
    exit 0
fi

# ─── Override path (audited) ──────────────────────────────────────────────
if [[ -n "${ALLOW_SECRETS_IN_COMMIT:-}" && "$MODE" == "staged" ]]; then
    mkdir -p "$REPO/core/logs"
    {
        echo "$(date +%Y-%m-%dT%H:%M:%S)" \
             "override=${ALLOW_SECRETS_IN_COMMIT}" \
             "user=${USER:-${USERNAME:-unknown}}" \
             "agent=${MIND_AGENT:-unbound}"
    } >> "$REPO/core/logs/secret-scanner-overrides.log"
    echo "[secret-scanner] OVERRIDDEN: ${ALLOW_SECRETS_IN_COMMIT}" >&2
    exit 0
fi

# ─── Patterns ─────────────────────────────────────────────────────────────
# Combined ERE alternation. Order doesn't matter; first match per line wins.
patterns='(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|ghr_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})'

# ─── Path allowlist ───────────────────────────────────────────────────────
# Files whose nature is to contain pattern strings (this script's regex
# definitions, test fixtures with intentional realistic-shaped tokens,
# gitignore patterns enumerating sensitive shapes).
allowed_path() {
    case "$1" in
        core/scripts/check-no-hardcoded-secrets.sh) return 0 ;;
        core/scripts/tests/fixtures/*)              return 0 ;;
        .gitignore)                                 return 0 ;;
    esac
    return 1
}

# ─── --scan-password-class: the PASSWORD class at HEAD () ─────────
# SELF-CONTAINED AND EXITS HERE. It sits after allowed_path() because it reuses
# the per-file allowlist, and ahead of the token scan because it must not share
# that scan's report: the token report prints the matched line, and this one must
# never print a byte of a value. Everything the classifier emits is DERIVED:
# path, line number, sub-class, tier, length, character-class letters.
# Exit 0 = no LIKELY hit. Exit 1 = LIKELY hit(s) (audit mode, never a commit
# gate). Exit 2 = INCONCLUSIVE: nothing in scope to scan, git failed, awk absent,
# or the self-check misclassified a synthetic hit. Never reported as clean.
# ALLOW_SECRETS_IN_COMMIT does not apply. The per-line and per-file bypasses do.
# Why audit-only, tiered, redacted, and the measured false-positive rates:
# core/config/rationale/secret-scanner-password-class.md
if [[ "$MODE" == "password" ]]; then
    command -v awk >/dev/null 2>&1 || {
        echo "[secret-scanner] --scan-password-class INCONCLUSIVE: awk is not on PATH, so nothing was classified. This is NOT a clean result." >&2
        exit 2
    }

    # One ERE per sub-class, all for `git grep -I -n -i -E`. A "literal" is a quoted
    # string of 8+ characters with no whitespace and no template syntax ($ < > { }
    # ( ) % *), so `${VAR}`, `<placeholder>` and `%s` never count as a value.
    # Heredocs keep the quoting readable; `read -r` keeps every backslash literal.
    IFS= read -r pw_assign <<'RE' || true
(passw(or)?d|pwd)[A-Za-z0-9_]*["']?[[:space:]]*(:=|=>|=|:)[[:space:]]*("[^"[:space:]$<>{}()%*\\]{8,}"|'[^'[:space:]$<>{}()%*\\]{8,}')
RE
    IFS= read -r pw_fallback <<'RE' || true
(passw(or)?d|pwd)[^;]*([?][?]|[|][|]|[?]:|[[:space:]]or[[:space:]])[[:space:]]*("[^"[:space:]$<>{}()%*\\]{8,}"|'[^'[:space:]$<>{}()%*\\]{8,}')
RE
    IFS= read -r pw_default <<'RE' || true
(getenv|environ[.]get|getordefault|[.]get)[(][[:space:]]*["'][A-Za-z0-9_.-]*(passw(or)?d|pwd)[A-Za-z0-9_.-]*["'][[:space:]]*,[[:space:]]*("[^"[:space:]$<>{}()%*\\]{8,}"|'[^'[:space:]$<>{}()%*\\]{8,}')|[$][{][A-Za-z0-9_]*(passw(or)?d|pwd)[A-Za-z0-9_]*:?-[^}[:space:]$<>{}()%*\\]{8,}[}]
RE
    IFS= read -r pw_url <<'RE' || true
[A-Za-z][A-Za-z0-9+.-]*://[^/[:space:]$<>{}()%*\\:@"']+:[^/[:space:]$<>{}()%*\\@"']{3,}@
RE
    IFS= read -r pw_conn <<'RE' || true
(^|[;"' ])(password|pwd)=[^;"'[:space:]$<>{}()%*\\]{4,}[;"']
RE

    # Scope is an EXCLUSION list (prose and data), not an inclusion list of
    # extensions: a new language or config format is scanned by default.
    pw_scope=(. ':(exclude)*.md' ':(exclude)*.jsonl' ':(exclude)*.txt' ':(exclude)*.lock'
              ':(exclude)*.csv' ':(exclude)*.log' ':(exclude)*.svg' ':(exclude)*.map'
              ':(exclude)*.min.*' ':(exclude)*package-lock.json')

    # The classifier. Input: `sub-class:path:lineno:content`. Output: sections of
    # path:lineno [sub-class] len=N classes=LUds, then one @@SUMMARY line. It
    # extracts the literal ONLY to measure it (length, character classes, placeholder
    # vocabulary) and prints none of it. Tier order: a RICH literal (10+ chars, 3+
    # character classes) outside a test path is LIKELY even when it contains a
    # placeholder word, because a weak real password ("...admin...") would otherwise
    # be demoted; test paths come next, then placeholder vocabulary, then possible.
    IFS= read -r -d '' pw_awk <<'AWK' || true
function istest(p,    q) {
    q = tolower(p)
    return (q ~ /(^|\/)(__tests__|__mocks__|tests?|specs?|fixtures?|mocks?|e2e|stories|testdata)(\/|$)|[.](test|spec)[.]|_test[.]|(^|\/)test_/)
}
function isph(l) {
    return (tolower(l) ~ /change[-_]?me|your[-_]|example|placeholder|dummy|sample|redacted|xxxxx|not[-_]?a[-_]?real|fake|test[-_]?pass|hunter2|letmein|secret(value)?$|password|passw0rd|p@ssw0rd|admin|root|default/)
}
function quoted_at_start(s) {
    if (match(s, /^"[^" \t$<>{}()%*\\]+"/) || match(s, /^'[^' \t$<>{}()%*\\]+'/)) return substr(s, 2, RLENGTH - 2)
    return ""
}
function lit_assign(c,    lc, pos, st, ln, l) {
    lc = tolower(c); pos = 1
    while (match(substr(lc, pos), /(passw(or)?d|pwd)[[:alnum:]_]*["']?[ \t]*(:=|=>|=|:)[ \t]*/)) {
        st = RSTART; ln = RLENGTH
        l = quoted_at_start(substr(c, pos + st - 1 + ln))
        if (length(l) >= 8) return l
        pos = pos + st
    }
    return ""
}
function lit_fallback(c,    lc, seg, lseg, pos, st, ln, l, last) {
    lc = tolower(c)
    if (!match(lc, /passw(or)?d|pwd/)) return ""
    seg = substr(c, RSTART); lseg = tolower(seg); last = ""; pos = 1
    while (match(substr(lseg, pos), /([?][?]|[|][|]|[?]:|[ \t]or[ \t])[ \t]*/)) {
        st = RSTART; ln = RLENGTH
        if (index(substr(seg, 1, pos + st - 1), ";") == 0) {
            l = quoted_at_start(substr(seg, pos + st - 1 + ln))
            if (length(l) >= 8) last = l
        }
        pos = pos + st
    }
    return last
}
function lit_default(c,    lc, st, ln, k, seg) {
    lc = tolower(c)
    if (match(lc, /(getenv|environ[.]get|getordefault|[.]get)[(][ \t]*["'][[:alnum:]_.-]*(passw(or)?d|pwd)[[:alnum:]_.-]*["'][ \t]*,[ \t]*/)) {
        st = RSTART; ln = RLENGTH
        k = quoted_at_start(substr(c, st + ln))
        if (length(k) >= 8) return k
    }
    if (match(lc, /[$][{][[:alnum:]_]*(passw(or)?d|pwd)[[:alnum:]_]*:?-[^}]+[}]/)) {
        seg = substr(c, RSTART, RLENGTH)
        sub(/^[^-]*-/, "", seg); sub(/[}]$/, "", seg)
        if (length(seg) >= 8) return seg
    }
    return ""
}
function lit_url(c,    seg) {
    if (!match(c, /[A-Za-z][A-Za-z0-9+.-]*:\/\/[^\/ \t$<>{}()%*\\:@"']+:[^\/ \t$<>{}()%*\\@"']+@/)) return ""
    seg = substr(c, RSTART, RLENGTH)
    sub(/^[^:]*:\/\/[^:]*:/, "", seg); sub(/@$/, "", seg)
    return seg
}
function lit_conn(c,    lc, seg) {
    lc = tolower(c)
    if (!match(lc, /(^|[;"' ])(password|pwd)=[^;"' \t$<>{}()%*\\]+[;"']/)) return ""
    seg = substr(c, RSTART, RLENGTH)
    sub(/^[^=]*=/, "", seg); sub(/.$/, "", seg)
    return seg
}
BEGIN { cap = 25 }
{
    s = $0
    i = index(s, ":"); sb = substr(s, 1, i - 1); s = substr(s, i + 1)
    i = index(s, ":"); path = substr(s, 1, i - 1); s = substr(s, i + 1)
    i = index(s, ":"); ln = substr(s, 1, i - 1); c = substr(s, i + 1)
    key = path ":" ln
    if (key in seen) next
    seen[key] = 1
    if (sb == "assign") lit = lit_assign(c)
    else if (sb == "fallback") lit = lit_fallback(c)
    else if (sb == "default") lit = lit_default(c)
    else if (sb == "url") lit = lit_url(c)
    else lit = lit_conn(c)
    if (lit == "") {
        # git grep matched but the classifier could not read a literal: never drop it silently
        t = istest(path) ? "test_path" : "possible"
        cnt[t]++
        row = "    " path ":" ln " [" sb "] len=? classes=? (unreadable by the classifier)"
    } else {
        n = length(lit); cl = ""
        if (lit ~ /[[:lower:]]/) cl = cl "l"
        if (lit ~ /[[:upper:]]/) cl = cl "U"
        if (lit ~ /[[:digit:]]/) cl = cl "d"
        if (lit ~ /[^[:alnum:]]/) cl = cl "s"
        rich = (n >= 10 && length(cl) >= 3)
        if (rich && !istest(path)) t = "LIKELY"
        else if (istest(path)) t = "test_path"
        else if (isph(lit)) t = "placeholder"
        else t = "possible"
        cnt[t]++
        row = "    " path ":" ln " [" sb "] len=" n " classes=" cl
    }
    if (t == "placeholder") next
    if (t == "LIKELY" || (shown[t]++) < cap) rows[t] = rows[t] row "\n"
    else more[t]++
}
END {
    if (cnt["LIKELY"] > 0) printf "LIKELY - each fails the audit:\n%s", rows["LIKELY"]
    if (cnt["possible"] > 0) {
        printf "possible - listed, does not fail the audit:\n%s", rows["possible"]
        if (more["possible"] > 0) printf "    (+%d more not listed)\n", more["possible"]
    }
    if (cnt["test_path"] > 0) {
        printf "test-path - listed, does not fail the audit (live test-account passwords get committed in test paths too):\n%s", rows["test_path"]
        if (more["test_path"] > 0) printf "    (+%d more not listed)\n", more["test_path"]
    }
    printf "@@SUMMARY likely=%d possible=%d test_path=%d placeholder=%d\n", cnt["LIKELY"], cnt["possible"], cnt["test_path"], cnt["placeholder"]
}
AWK

    pw_classify() { printf '%s' "$1" | LC_ALL=C awk "$pw_awk"; }
    pw_inconclusive() {
        echo "[secret-scanner] --scan-password-class INCONCLUSIVE: $1. This is NOT a clean result." >&2
        exit 2
    }

    # SELF-CHECK: one synthetic hit per sub-class, a test-path twin and a
    # placeholder. The literal is assembled here so this file never holds a whole
    # credential-shaped string. Anything but the expected tally means the classifier
    # (or this box's awk) is not seeing what the real scan would need it to see.
    pw_a='Ab1!'"cdefghij"
    pw_syn="assign:src/a.js:1:const password = \"${pw_a}\";"$'\n'
    pw_syn+="fallback:src/b.js:2:const pw = process.env.APP_PASSWORD ?? \"${pw_a}\";"$'\n'
    pw_syn+="default:src/c.py:3:pw = os.getenv(\"APP_PASSWORD\", \"${pw_a}\")"$'\n'
    pw_syn+="default:src/d.sh:4:echo \"\${APP_PASSWORD:-${pw_a}}\""$'\n'
    pw_syn+="url:src/e.js:5:const u = \"https://svc:${pw_a}@host.invalid/x\";"$'\n'
    pw_syn+="conn:src/f.cs:6:var c = \"Server=h;Password=${pw_a};\";"$'\n'
    pw_syn+="assign:tests/g.js:7:const password = \"${pw_a}\";"$'\n'
    pw_syn+="assign:src/h.js:8:const password = \"changeme-please\";"$'\n'
    pw_syn_out=$(pw_classify "$pw_syn") || pw_syn_out=""
    pw_syn_sum="${pw_syn_out##*@@SUMMARY }"
    [[ "$pw_syn_sum" == "likely=6 possible=0 test_path=1 placeholder=1" ]] \
        || pw_inconclusive "the built-in self-check misclassified its synthetic hits (expected 'likely=6 possible=0 test_path=1 placeholder=1', got '${pw_syn_sum:0:80}'); this box's awk may not support the classifier"

    # POPULATION: how many text files the scan can actually see. Zero is not "clean".
    pw_rc=0
    pw_files=$(git grep -I -c '' HEAD -- "${pw_scope[@]}" 2>/dev/null) || pw_rc=$?
    [[ $pw_rc -ge 2 ]] && pw_inconclusive "git grep could not read HEAD (rc=${pw_rc}); is this a repo with a commit?"
    pw_pop=0
    [[ -n "$pw_files" ]] && pw_pop=$(printf '%s\n' "$pw_files" | wc -l | tr -d ' ')
    [[ "$pw_pop" -gt 0 ]] || pw_inconclusive "no text file at HEAD is in scope, so there was nothing to scan"

    pw_stream=""
    pw_allowed=0
    pw_marked=0
    pw_skip_re='secret-scanner:[[:space:]]*skip'
    for pw_sub in assign fallback default url conn; do
        case "$pw_sub" in
            assign)   pw_re="$pw_assign" ;;
            fallback) pw_re="$pw_fallback" ;;
            default)  pw_re="$pw_default" ;;
            url)      pw_re="$pw_url" ;;
            conn)     pw_re="$pw_conn" ;;
        esac
        pw_rc=0
        pw_raw=$(git grep -I -n -i -E "$pw_re" HEAD -- "${pw_scope[@]}" 2>/dev/null) || pw_rc=$?
        [[ $pw_rc -ge 2 ]] && pw_inconclusive "git grep failed on the ${pw_sub} pattern (rc=${pw_rc})"
        [[ -z "$pw_raw" ]] && continue
        pw_raw=$(printf '%s\n' "$pw_raw" | sed 's/^HEAD://')
        while IFS= read -r gl; do
            [[ -z "$gl" ]] && continue
            if allowed_path "${gl%%:*}"; then pw_allowed=$((pw_allowed + 1)); continue; fi
            if [[ "$gl" =~ $pw_skip_re ]]; then pw_marked=$((pw_marked + 1)); continue; fi
            pw_stream+="${pw_sub}:${gl}"$'\n'
        done <<< "$pw_raw"
    done

    pw_out=$(pw_classify "$pw_stream") || pw_inconclusive "the classifier failed on the real scan"
    pw_sum="${pw_out##*@@SUMMARY }"
    pw_body="${pw_out%@@SUMMARY *}"
    pw_likely="${pw_sum#likely=}";           pw_likely="${pw_likely%% *}"
    pw_possible="${pw_sum#*possible=}";      pw_possible="${pw_possible%% *}"
    pw_testpath="${pw_sum#*test_path=}";     pw_testpath="${pw_testpath%% *}"
    pw_placeholder="${pw_sum#*placeholder=}"

    pw_branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')
    pw_sha=$(git rev-parse --short=7 HEAD 2>/dev/null || echo '?')
    echo "[secret-scanner] --scan-password-class at HEAD (${pw_branch}@${pw_sha}): scanned ${pw_pop} in-scope text file(s); ${pw_allowed} hit(s) allowlisted by path, ${pw_marked} marked 'secret-scanner: skip'."
    printf '%s' "$pw_body"
    echo "tiers: LIKELY=${pw_likely} possible=${pw_possible} test-path=${pw_testpath} placeholder=${pw_placeholder} (placeholder hits are counted, not listed)"
    if [[ "$pw_likely" -gt 0 ]]; then
        echo "[secret-scanner] PASSWORD-CLASS AUDIT: ${pw_likely} LIKELY hit(s). A LIKELY hit is a CANDIDATE, not a confirmed exposure: read the line, and if the credential is live ROTATE it at the issuer first (it is in history whatever happens to the file). False positive: add '# secret-scanner: skip' to the line, or the path to allowed_path()."
        exit 1
    fi
    echo "[secret-scanner] --scan-password-class CLEAN: no LIKELY hit across ${pw_pop} in-scope text file(s)."
    exit 0
fi

# ─── Scan ─────────────────────────────────────────────────────────────────
# Two modes, one report. Each branch below produces `raw` in the SAME
# `path:lineno:content` shape; everything after the branch is shared, which is
# what keeps the two modes from drifting into two different report formats.
hits=0
hit_report=""
raw=""

if [[ "$MODE" == "head" ]]; then
    # ─── Scan committed content at HEAD ───────────────────────────────────
    # `git grep <rev>` emits `HEAD:path:lineno:content` — one extra leading
    # field vs `--cached`. Strip it so both modes hand the SAME
    # `path:lineno:content` shape to the shared regroup loop below; that
    # shared shape is what keeps the two modes from drifting into two
    # different report formats.
    # -I skips BINARY files, matching the scope staged mode ALREADY declares at
    # its numstat pre-filter below ("regex on binary is noise", ~L147). Audit
    # mode scanning them was the anomaly, not a feature: `git grep` emits a
    # DIFFERENT line shape for a binary match — `Binary file HEAD:blob.bin
    # matches` — which the `sed 's/^HEAD://'` + `${gl%%:*}` extraction below
    # resolves to the literal path "Binary file HEAD". That named a file nobody
    # could open, and it was suppressable by NEITHER bypass: allowed_path() is
    # keyed on real repo paths, and a binary carries no line to hold a
    # `# secret-scanner: skip` marker. One false positive would therefore wedge
    # the  recurring HEAD audit red with no remedy available.
    # Measured (): -I drops the binary line and leaves the text match
    # and its correct path untouched — it costs no detection on anything staged
    # mode would have scanned. Deliberately NOT `-a` (treat binaries as text):
    # that keeps the unusable report and answers the scope question differently
    # in the two modes, which is the drift this comment block exists to prevent.
    raw=$(git grep -I -nE "$patterns" HEAD 2>/dev/null || true)
    raw=$(printf '%s\n' "$raw" | sed 's/^HEAD://')
    # The allowlist is applied to RESULTS here, not to inputs as in staged
    # mode. Staged mode can pre-filter because numstat hands it a short,
    # already-enumerated file list; a HEAD scan has no such list short of
    # enumerating every tracked file, so filtering after the grep is both
    # cheaper and exactly equivalent.
    filtered=""
    while IFS= read -r gl; do
        [[ -z "$gl" ]] && continue
        allowed_path "${gl%%:*}" && continue
        filtered+="$gl"$'\n'
    done <<< "$raw"
    raw="$filtered"
else

# ─── Scan staged content (Gate 8) ─────────────────────────────────────────
# git diff --cached --numstat outputs `adds\tdels\tpath` per file. Binary
# files show `-\t-\tpath` — we skip them (regex on binary is noise). Deleted
# files don't appear with --diff-filter=ACM.
#
# Collect in-scope staged files (non-binary, not allowlisted) via numstat —
# the SAME filter as the prior per-file loop (identical file set): binary files
# (adds=="-") and allowed_path() files are excluded so the scan never touches
# them.
staged_files=()
while IFS=$'\t' read -r adds dels path; do
    [[ -z "$path" ]] && continue
    [[ "$adds" == "-" ]] && continue      # binary
    allowed_path "$path" && continue
    staged_files+=("$path")
done < <(git diff --cached --numstat --diff-filter=ACM)

if [[ ${#staged_files[@]} -gt 0 ]]; then
    # ONE `git grep --cached` over ALL in-scope files instead of a per-file
    # `git show ":$path" | grep` (one subprocess PER FILE — ~76s on the 436-file
    # v2.5.0 plant, ). `--cached` greps the STAGED index content — the
    # same blob `git show ":$path"` returned — so this preserves the FULL staged
    # blob scan (every line, not diff-only): detection stays IDENTICAL (same
    # $patterns, same all-line coverage, verified git-grep-vs-grep ERE parity).
    # Output shape: `path:lineno:content` (git grep -n); no matches => exit 1.
    raw=$(git grep --cached -nE "$patterns" -- "${staged_files[@]}" 2>/dev/null || true)
fi

fi   # end mode branch

# ─── Shared: per-line skip marker + regroup ───────────────────────────────
# Both modes reach here with the SAME `path:lineno:content` stream, so the
# per-line bypass and the report format are defined exactly once.
raw=$(printf '%s\n' "$raw" | grep -vE 'secret-scanner:[[:space:]]*skip' || true)

if [[ -n "$raw" ]]; then
    # Regroup git grep's flat `path:lineno:content` stream into the prior
    # report shape: one `path:` header per file, then `    lineno:content`
    # (truncated 200). hits = distinct files (git grep emits a file's matches
    # contiguously, so a path change marks a new file block).
    prev=""
    while IFS= read -r gl; do
        [[ -z "$gl" ]] && continue
        path="${gl%%:*}"           # path (before first colon)
        linecontent="${gl#*:}"     # lineno:content — same shape as old grep -n
        if [[ "$path" != "$prev" ]]; then
            [[ -n "$prev" ]] && hit_report+=$'\n'   # blank line ends prior block
            hit_report+="${path}:"$'\n'
            hits=$((hits + 1))
            prev="$path"
        fi
        hit_report+="    ${linecontent:0:200}"$'\n'
    done <<< "$raw"
    [[ -n "$prev" ]] && hit_report+=$'\n'           # trailing blank after last block
fi

# ─── Verdict ──────────────────────────────────────────────────────────────
if [[ $hits -gt 0 && "$MODE" == "head" ]]; then
    cat >&2 <<EOF

[secret-scanner] HEAD AUDIT — $hits committed file(s) contain token-shaped strings:

$hit_report
These are ALREADY COMMITTED. The pre-commit gate cannot have caught them: it is
diff-scoped, so anything committed before it landed is outside what it can see.

ROTATE FIRST. The value is in git history and stays there whether or not the
file is scrubbed, so removing the file is hygiene, not containment. Treat every
hit as live until the credential has been rotated at its issuer.

Then, if a hit is a FALSE POSITIVE (a fixture, a doc example, a regex):
  1. Per-line:   add  '# secret-scanner: skip'  to the matching line
  2. Per-file:   add the path to allowed_path() in
                 core/scripts/check-no-hardcoded-secrets.sh

ALLOW_SECRETS_IN_COMMIT does NOT apply here — it is a per-commit bypass and is
deliberately ignored in audit mode.

EOF
elif [[ $hits -gt 0 ]]; then
    cat >&2 <<EOF

[secret-scanner] BLOCKED — $hits file(s) contain token-shaped strings:

$hit_report
Bypass options (least-broad to most-broad):

  1. Per-line:   add  '# secret-scanner: skip'  to the matching line
  2. Per-file:   add the path to allowed_path() in
                 core/scripts/check-no-hardcoded-secrets.sh
  3. Per-commit: ALLOW_SECRETS_IN_COMMIT="<reason>" git commit ...

If these are REAL credentials:
  - Remove them from the file before committing.
  - Rotate them — they have already touched disk and may be in shell history.
  - Do NOT use bypass option 3 as a shortcut.

EOF
fi

# Non-zero on ANY hit, in BOTH modes. Kept outside the branch on purpose: with
# the exit inside the staged arm only, audit mode printed a full findings report
# and still exited 0, so the recurring audit that consumes this exit code could
# never fire on the residue it exists to find (caught by the positive control
# during  — a report nobody acts on is the same silence as no report).
if [[ $hits -gt 0 ]]; then
    exit 1
fi

exit 0
