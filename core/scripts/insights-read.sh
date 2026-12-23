#!/usr/bin/env bash
# Read and manage captured insights from <agent>/insights.jsonl.
#
# Usage:
#   insights-read.sh                    # unprocessed insights (JSON array)
#   insights-read.sh --all              # all insights (JSON array)
#   insights-read.sh --mark-processed   # mark all unprocessed as processed
#   insights-read.sh --count            # count of unprocessed insights
#   insights-read.sh --newest N         # the N newest unprocessed, newest first
#   insights-read.sh --newest N --brief # same, one line each: "YYYY-MM-DD HH:MM  snippet"
#
# Entries are stored in append order, so the bare read is oldest first. --newest
# sorts by timestamp (an entry without one sorts last) so a caller that wants
# the latest few never slices the oldest by mistake.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

INSIGHTS_AGENT_DIR="$AGENT_DIR" python3 -c "
import json, os, sys
from pathlib import Path

agent_dir = os.environ.get('INSIGHTS_AGENT_DIR', '')
if not agent_dir:
    if '--brief' not in sys.argv:
        print('0' if len(sys.argv) > 1 and sys.argv[1] == '--count' else '[]')
    sys.exit(0)

filepath = Path(agent_dir) / 'insights.jsonl'
if not filepath.exists():
    if '--brief' not in sys.argv:
        print('0' if len(sys.argv) > 1 and sys.argv[1] == '--count' else '[]')
    sys.exit(0)

entries = []
for line in filepath.read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if line:
        entries.append(json.loads(line))

mode = sys.argv[1] if len(sys.argv) > 1 else ''

if mode == '--newest':
    try:
        n = int(sys.argv[2])
    except (IndexError, ValueError):
        print('usage: insights-read.sh --newest N [--brief]', file=sys.stderr)
        sys.exit(2)
    unprocessed = [e for e in entries if not e.get('processed', False)]
    dated = sorted((e for e in unprocessed if isinstance(e.get('timestamp'), str) and e['timestamp']),
                   key=lambda e: e['timestamp'], reverse=True)
    undated = [e for e in unprocessed if e not in dated]
    picked = (dated + undated)[:max(n, 0)]
    if '--brief' in sys.argv[3:]:
        for e in picked:
            text = ' '.join(str(e.get('content', '')).split())
            snip = text if len(text) <= 140 else text[:140] + '\u2026'
            ts = e.get('timestamp')
            ts = ts[:16].replace('T', ' ') if isinstance(ts, str) and ts else '(no time)'
            print(ts + '  ' + snip)
    else:
        json.dump(picked, sys.stdout, indent=2, ensure_ascii=False)
elif mode == '--all':
    json.dump(entries, sys.stdout, indent=2, ensure_ascii=False)
elif mode == '--count':
    print(sum(1 for e in entries if not e.get('processed', False)))
elif mode == '--mark-processed':
    for e in entries:
        e['processed'] = True
    with open(filepath, 'w', encoding='utf-8') as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + '\n')
    print(f'Marked {len(entries)} insights as processed')
else:
    unprocessed = [e for e in entries if not e.get('processed', False)]
    json.dump(unprocessed, sys.stdout, indent=2, ensure_ascii=False)
" "$@"
