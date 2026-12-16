#!/usr/bin/env bash
# category-registry.sh — write world/config/categories.yaml, the category registry ().
#
#   bash core/scripts/category-registry.sh add --label L --definition "what belongs in it" \
#        [--alias A]... [--parent CATEGORY] [--tree-node KEY]
#   bash core/scripts/category-registry.sh set --category CATEGORY \
#        [--definition D] [--parent CATEGORY|''] [--tree-node KEY|'']
#   bash core/scripts/category-registry.sh alias --category CATEGORY --name N [--name N]...
#   bash core/scripts/category-registry.sh seed [--apply]
#
# CATEGORY is an id, a label or an alias. Any agent may add a category if it gives a
# definition. alias absorbs a category whose label is the name. Prints the category as it
# reads back from the file. Exit 0 done, 1 refused and nothing written, 2 usage or a store
# that cannot be read or written, 3 refused for a subagent. Read with category-resolve.sh.
# Schema and rules: core/config/conventions/category-registry.md.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/category-registry.py" "$@"
