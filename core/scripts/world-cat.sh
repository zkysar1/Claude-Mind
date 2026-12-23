#!/usr/bin/env bash
# world-cat.sh — Read a file from the world directory with correct path resolution.
# Usage: world-cat.sh <relative-path>
# Example: world-cat.sh program.md → cats $WORLD_DIR/program.md
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# Missing from the mirror does not mean missing from the world: a fresh box's first pull
# takes many minutes, so ask the store before calling the file absent ().
[ -e "$WORLD_DIR/$1" ] || exec bash "$CORE_ROOT/scripts/backend-cat.sh" cat "world/$1"
cat "$WORLD_DIR/$1"
