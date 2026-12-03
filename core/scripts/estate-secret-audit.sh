#!/usr/bin/env bash
# estate-secret-audit.sh -- the recurring secret audit's REPO LIST ().
#
# WHY.  ran `check-no-hardcoded-secrets.sh --scan-head` in ONE repo, so its
# recorded baseline ("HEAD is CLEAN") said nothing about the product repos, where the
# measured candidates sit (: the --scan-password-class mode found LIKELY hits in
# 2 of 65 checkouts, none covered by any scheduled run). This driver is the repo list:
# it runs BOTH scanner modes inside each repo of the estate and prints one line per repo.
# Rationale for the modes: core/config/rationale/secret-scanner-password-class.md.
#
# The estate is enumerated by product-repo-freshness.py --list (the single enumerator;
# there is no second list here). Test seam: ESTATE_SECRET_AUDIT_LIST_CMD replaces it,
# ESTATE_SECRET_AUDIT_SCANNER replaces the scanner path.
#
# OUTPUT (one line per listed path, then a DENOMINATOR line and a VERDICT line):
#   <path> <branch>@<sha> head=<rc> tokens=<files> password=<rc> likely=<n> pop=<n>
#   <path> NOT-A-REPO (no .git: a worktree container or a plain directory)
#   <path> UNSCANNABLE (<reason>)
# No matched value, line or literal is ever printed (guard-724): a LIKELY hit is a
# CANDIDATE, read it by running the scanner mode inside that repo (its report is redacted).
#
# EXIT: the worst per-repo rc, where 2 outranks 1 outranks 0. 1 = a scanner reported a hit
# in some repo. 2 = INCONCLUSIVE somewhere (enumerator unreadable or empty, a repo that
# could not be scanned, a scanner rc other than 0 or 1): never a clean result.
# NOT-A-REPO lines do not raise the rc; they are counted in the DENOMINATOR line.
# A checkout may sit on a feature branch: the branch@sha stays on every line.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
SCANNER="${ESTATE_SECRET_AUDIT_SCANNER:-$SCRIPT_DIR/check-no-hardcoded-secrets.sh}"

worst=0
bump() { [[ "$1" -gt "$worst" ]] && worst="$1"; return 0; }

list_rc=0
if [[ -n "${ESTATE_SECRET_AUDIT_LIST_CMD:-}" ]]; then
    list="$(bash -c "$ESTATE_SECRET_AUDIT_LIST_CMD" 2>/dev/null)" || list_rc=$?
else
    list="$(python3 "$SCRIPT_DIR/product-repo-freshness.py" --list --no-fetch 2>/dev/null)" || list_rc=$?
fi
list="$(printf '%s' "$list" | tr -d '\r')"
if [[ $list_rc -ne 0 || -z "$list" ]]; then
    echo "ESTATE DENOMINATOR: unknown (the enumerator returned rc=$list_rc and ${list:+some}${list:-no} paths); this is NOT a clean result"
    echo "ESTATE VERDICT: rc=2 INCONCLUSIVE"
    exit 2
fi

n_listed=0; n_scanned=0; n_notrepo=0; n_unscannable=0; n_hit=0
while IFS= read -r p; do
    [[ -z "$p" ]] && continue
    n_listed=$((n_listed + 1))
    if [[ ! -d "$p" ]]; then
        echo "$p UNSCANNABLE (listed by the enumerator but the directory does not exist)"
        n_unscannable=$((n_unscannable + 1)); bump 2; continue
    fi
    if [[ ! -e "$p/.git" ]]; then
        echo "$p NOT-A-REPO (no .git: a worktree container or a plain directory)"
        n_notrepo=$((n_notrepo + 1)); continue
    fi
    ref="$(git -C "$p" rev-parse --abbrev-ref HEAD 2>/dev/null)@$(git -C "$p" rev-parse --short=7 HEAD 2>/dev/null)"
    if [[ "$ref" == "@" ]] || ! git -C "$p" rev-parse --verify -q HEAD >/dev/null 2>&1; then
        echo "$p UNSCANNABLE (git cannot read HEAD)"
        n_unscannable=$((n_unscannable + 1)); bump 2; continue
    fi
    head_out="$(cd "$p" && bash "$SCANNER" --scan-head 2>&1)"; head_rc=$?
    pw_out="$(cd "$p" && bash "$SCANNER" --scan-password-class 2>&1)"; pw_rc=$?
    tokens="$(printf '%s\n' "$head_out" | sed -n 's/.*HEAD AUDIT [^0-9]*\([0-9][0-9]*\) committed.*/\1/p' | head -n 1)"
    [[ -z "$tokens" ]] && { [[ $head_rc -eq 0 ]] && tokens=0 || tokens='?'; }
    likely="$(printf '%s\n' "$pw_out" | sed -n 's/^tiers: LIKELY=\([0-9][0-9]*\).*/\1/p' | head -n 1)"
    [[ -z "$likely" ]] && likely='?'
    pop="$(printf '%s\n' "$pw_out" | sed -n 's/.*scanned \([0-9][0-9]*\) in-scope.*/\1/p' | head -n 1)"
    [[ -z "$pop" ]] && pop='?'
    echo "$p $ref head=$head_rc tokens=$tokens password=$pw_rc likely=$likely pop=$pop"
    n_scanned=$((n_scanned + 1))
    for rc in "$head_rc" "$pw_rc"; do
        case "$rc" in
            0) : ;;
            1) bump 1 ;;
            *) bump 2 ;;
        esac
    done
    if [[ $head_rc -eq 1 || $pw_rc -eq 1 ]]; then n_hit=$((n_hit + 1)); fi
done <<< "$list"

echo "ESTATE DENOMINATOR: $n_listed path(s) from the enumerator; $n_scanned scanned in both modes, $n_hit with a hit, $n_notrepo not a repo, $n_unscannable unscannable"
case "$worst" in
    0) echo "ESTATE VERDICT: rc=0 CLEAN across $n_scanned scanned repo(s)" ;;
    1) echo "ESTATE VERDICT: rc=1 CANDIDATE hit(s) in $n_hit repo(s): run the scanner mode inside each named repo for its redacted report" ;;
    *) echo "ESTATE VERDICT: rc=2 INCONCLUSIVE: at least one repo or the enumerator could not be scanned; this is NOT a clean result" ;;
esac
exit "$worst"
