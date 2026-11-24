#!/usr/bin/env bash
# test_meta_update_end_of_options.sh — aspirations-meta-update.sh and aspirations-update.sh accept a
# value that starts with a hyphen AFTER a `--` separator, and still refuse an unknown flag before it
# (; the refusal itself is ).
#
# Before this, the `-*)` arm matched any leading hyphen, so a signed value such as a calibration bias of
# -0.014 could not be written at all. The wrapper is copied into a throwaway tree with a stub runtime
# whose rt_call records the JSON body it was handed, so nothing here touches a live store or daemon.
#
# Run: bash core/scripts/tests/test_meta_update_end_of_options.sh

set -euo pipefail
unset CLAUDECODE ZAKCODE_SESSION

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL="$SCRIPT_DIR/.."
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/core/scripts"
cp "$REAL/_argv_strict.sh" "$REAL/aspirations-meta-update.sh" "$REAL/aspirations-update.sh" "$TMP/core/scripts/"
cat > "$TMP/core/scripts/_runtime.sh" <<'STUB'
rt_python_launcher() { if command -v python3 >/dev/null 2>&1 && python3 -c 1 2>/dev/null; then echo python3; else echo "py -3"; fi; }
rt_url_encode() { printf '%s' "$1"; }
rt_call() {
  local prev=""
  for a in "$@"; do
    if [ "$prev" = "--body-string" ]; then printf '%s' "$a" > "$STUB_BODY_FILE"; fi
    prev="$a"
  done
  echo '{"data": {}}'
}
rt_try_autospawn() { return 1; }
STUB
export STUB_BODY_FILE="$TMP/body.json"
META="$TMP/core/scripts/aspirations-meta-update.sh"
UPD="$TMP/core/scripts/aspirations-update.sh"

PASS=0; FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS+1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL+1)); }
run() { local out rc; rm -f "$STUB_BODY_FILE"; out=$(MIND_AGENT=zeta bash "$@" 2>&1) && rc=0 || rc=$?; printf '%s\nRC=%s\n' "$out" "$rc"; }
body() { cat "$STUB_BODY_FILE" 2>/dev/null || echo NOBODY; }

echo "Test 1: meta-update, a negative value after -- reaches the daemon call unchanged"
out=$(run "$META" --source agent -- confidence_calibration_bias -0.014)
b=$(body)
if grep -q 'RC=0' <<<"$out" && grep -q '"confidence_calibration_bias": -0.014' <<<"$b"; then pass "body $b"; else fail "out=$out body=$b"; fi

echo "Test 2: meta-update, the same negative WITHOUT -- is still refused (exit 2, no daemon call)"
out=$(run "$META" --source agent confidence_calibration_bias -0.014)
if grep -q 'RC=2' <<<"$out" && grep -q "unknown option '-0.014'" <<<"$out" && [ "$(body)" = NOBODY ]; then pass "refused"; else fail "out=$out"; fi

echo "Test 3: meta-update, an unknown flag BEFORE -- is still refused (the g-115-5438 regression stays out)"
out=$(run "$META" --source agent --bogus -- confidence_calibration_bias -0.014)
if grep -q 'RC=2' <<<"$out" && grep -q "unknown option '--bogus'" <<<"$out" && [ "$(body)" = NOBODY ]; then pass "refused"; else fail "out=$out"; fi

echo "Test 4: meta-update, a plain positive write is unchanged"
out=$(run "$META" --source agent some_field 3)
b=$(body)
if grep -q 'RC=0' <<<"$out" && grep -q '"some_field": 3' <<<"$b"; then pass "body $b"; else fail "out=$out body=$b"; fi

echo "Test 5: update, a negative value after -- is accepted; without -- it is refused"
out=$(run "$UPD" --source agent -- asp-001 bias -0.5)
b=$(body)
if grep -q 'RC=0' <<<"$out" && grep -q -- '-0.5' <<<"$b"; then pass "accepted, body $b"; else fail "out=$out body=$b"; fi
out=$(run "$UPD" --source agent asp-001 bias -0.5)
if grep -q 'RC=2' <<<"$out" && grep -q "unknown option '-0.5'" <<<"$out"; then pass "refused without separator"; else fail "out=$out"; fi

echo "Passed: $PASS  Failed: $FAIL"
[ "$FAIL" -eq 0 ]
