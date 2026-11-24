#!/usr/bin/env python3
"""Mechanical citation check for /fresh-eyes-code findings ().

Each finding carries `file` and a verbatim `evidence_snippet` (1-5 lines copied from that file).
A snippet line that is not found in the cited file (a fixed-string match, the grep -F semantic,
CRLF read as LF, leading and trailing blanks ignored) leaves the finding UNVERIFIED: its severity
drops to `informs` and its summary gains ' (citation unverified)'. The finding is never removed
here (Phase 4.5 owns removal); a downgrade is recorded in `snippet_status`.

Usage: echo '<JSON list of findings>' | py -3 core/scripts/finding-snippet-check.py [--root DIR]
Output: the same list on stdout, each finding with snippet_status = verified | unverified | none.
A finding with severity informs and no snippet (the zero-finding record) is status none, untouched.
Exit 0 always on well-formed input; 2 on input that is not a JSON list of objects.
"""
import json
import os
import sys

DOWNGRADE_NOTE = " (citation unverified)"


def _lines(text):
    return [ln.strip() for ln in text.replace("\r\n", "\n").split("\n")]


def check_finding(finding, root):
    snippet = [ln.strip() for ln in str(finding.get("evidence_snippet") or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    if not snippet:
        # no quote supplied: only the zero-finding informs record is exempt
        finding["snippet_status"] = "none" if finding.get("severity") == "informs" else "unverified"
    else:
        path = str(finding.get("file") or "")
        full = path if os.path.isabs(path) else os.path.join(root, path)
        try:
            with open(full, encoding="utf-8", errors="replace") as fh:
                body = fh.read().replace("\r\n", "\n")
            found = all(any(sn in ln for ln in body.split("\n")) for sn in snippet)
        except OSError:
            found = False
        finding["snippet_status"] = "verified" if found else "unverified"
    if finding["snippet_status"] == "unverified" and finding.get("severity") != "informs":
        finding["severity"] = "informs"
        finding["summary"] = str(finding.get("summary") or "") + DOWNGRADE_NOTE
    return finding


def main(argv):
    root = os.environ.get("PROJECT_ROOT") or os.getcwd()
    if "--root" in argv:
        root = argv[argv.index("--root") + 1]
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        print("finding-snippet-check: input is not JSON", file=sys.stderr)
        return 2
    if not isinstance(data, list) or not all(isinstance(f, dict) for f in data):
        print("finding-snippet-check: input must be a JSON list of finding objects", file=sys.stderr)
        return 2
    print(json.dumps([check_finding(f, root) for f in data], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
