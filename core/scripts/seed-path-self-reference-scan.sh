#!/usr/bin/env bash
# domain-leak-exempt: this scanner's PATTERNS array is a sentinel list of the EXACT
# leak strings the framework wants to find at the destination after transformations.
# Transformations (especially G1/G2 — X-Ayoai-→X-Mind-, AYOAI_→MIND_) MUST NOT rewrite
# these patterns, or the scanner will look for the post-transform values at destination
# and report the GOOD (correctly-renamed) tokens as leaks. The marker exempts this whole
# file from G1/G2/G3/G4 transformations during /seed plant.
# /seed verify check 7 — scan destination for source-repo path self-references.
#
# Usage: seed-path-self-reference-scan.sh <destination>
#
# Exit codes:
#   0 — clean (no references found)
#   1 — references found (printed to stdout)
#   2 — script error
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (g-115-11431, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

DEST="${1:-}"
if [ -z "$DEST" ] || [ ! -d "$DEST" ]; then
    echo "Usage: seed-path-self-reference-scan.sh <destination>" >&2
    exit 2
fi
DEST="$(cd "$DEST" && pwd)"

# Exemption-marker predicate, resolved ONCE per run from the single source of
# truth (g-115-10246). Reused with `grep -qE "$MARKER_RX"` below — never one
# interpreter spawn per candidate file. Fail loud rather than fall back: an
# empty pattern would make `grep -qE ""` match every file and drop the entire
# candidate set, reporting a clean seed over an unscanned tree.
MARKER_RX="$($PYLAUNCH "$SCRIPT_DIR/_domain_leak_marker.py" --print-ere 2>/dev/null || true)"
if [ -z "$MARKER_RX" ]; then
    echo "ERROR: cannot resolve the exemption-marker predicate from $SCRIPT_DIR/_domain_leak_marker.py" >&2
    echo "       Refusing to scan: an empty pattern would drop every candidate." >&2
    exit 2
fi

# Patterns that should NOT survive into a clean seed at destination
PATTERNS=(
    "Ayoai-Mind"
    "AyoAI"
    "AYOAI_"
    "X-Ayoai-"
)

# The deployment's own tokens (owner, workspace) are read from the world overlay at run time,
# not listed here: a shipped list of the names to look for is itself a leak of those names
# (g-115-13016). Fail loud: an unreadable overlay must not read as a clean scan.
LOCAL_SENTINELS="$($PYLAUNCH "$SCRIPT_DIR/_seed_local_overlay.py" print-sentinels)" || {
    echo "ERROR: cannot read the deployment-local sentinels (see above). Refusing to scan." >&2
    exit 2
}
while IFS= read -r tok; do
    if [ -n "$tok" ]; then
        PATTERNS+=("$tok")
    fi
done <<<"$LOCAL_SENTINELS"

HITS=0
for pat in "${PATTERNS[@]}"; do
    # Skip our own scanning script and the seed templates (which legitimately mention these tokens)
    MATCHES="$(grep -rln --include='*.md' --include='*.py' --include='*.sh' --include='*.yaml' --include='*.json' \
        --exclude-dir='.git' --exclude-dir='node_modules' --exclude-dir='.history' \
        --exclude-dir='seed-templates' \
        "$pat" "$DEST" 2>/dev/null || true)"
    if [ -n "$MATCHES" ]; then
        # Filter out:
        #  - .seed-backup-* dirs (pre-plant backups)
        #  - self-references in seed source / manifest
        #  - .claude/settings.local.json (per-machine, NOT shipped via manifest — pre-existing at destination)
        #  - .env.local (per-deployment secrets file, not shipped)
        #  - per-deployment session files that pre-exist at destination
        #  - files carrying the `domain-leak-exempt:` marker (intentional domain
        #    references in regex patterns, sentinels, fixtures — see
        #    `_seed_transforms.py::_has_domain_leak_exempt_marker`)
        FILTERED="$(echo "$MATCHES" \
            | grep -v "\.seed-backup-" \
            | grep -v "seed-path-self-reference-scan.sh" \
            | grep -v "/seed-manifest.yaml" \
            | grep -v "/settings.local.json" \
            | grep -v "/\.env\.local" \
            | grep -v "/active-agent-" \
            || true)"
        # Further filter: drop files that CLAIM the exemption. Anchored via the
        # shared predicate resolved once above (g-115-10246) — the bare
        # substring test this replaced dropped any file that merely mentioned
        # the marker in prose, which here means a real path self-reference leak
        # could hide behind one sentence about the marker.
        if [ -n "$FILTERED" ]; then
            FINAL=""
            while IFS= read -r f; do
                if [ -n "$f" ] && [ -f "$f" ]; then
                    if grep -qE "$MARKER_RX" "$f" 2>/dev/null; then
                        continue
                    fi
                    FINAL="${FINAL}${f}
"
                fi
            done <<<"$FILTERED"
            FILTERED="${FINAL%$'\n'}"
        fi
        if [ -n "$FILTERED" ]; then
            echo "  Pattern '$pat' found in:"
            echo "$FILTERED" | sed 's/^/    /'
            HITS=$((HITS + 1))
        fi
    fi
done

if [ $HITS -eq 0 ]; then
    exit 0
fi
exit 1
