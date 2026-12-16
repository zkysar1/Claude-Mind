#!/usr/bin/env bash
# category-resolve.sh — which category a label names, and which tree node it has ().
#
#   bash core/scripts/category-resolve.sh --label "<label, alias or id>" [--label ...]
#   bash core/scripts/category-resolve.sh --check
#
# Read-only. Prints one JSON object per label. "answer" is node (use "tree_node"), no-node or
# no-category, and the last two carry a reason. It never guesses from similar text. Exit 0
# answered, 1 --check found problems, 2 usage or a store that cannot be read.
# Schema and answers: core/config/conventions/category-registry.md.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/category-registry.py" resolve "$@"
