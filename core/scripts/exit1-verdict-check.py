#!/usr/bin/env python3
"""
exit1-verdict-check.py — Advisory check for scripts documenting exit 1 as a verdict.

WHAT THIS CHECKS.
Scans core/scripts/*.py for scripts whose docstring or header documents exit 1 as
a verdict (block, refuse, alert, would block, deny, reject, conflict, drift, etc.).

WHY ADVISORY, NOT DENY.
Measured false-positive rate: 27.1% (19 false positives out of 70 hits, g-306-741).
A deny posture would block commits on scripts where exit 1 means error/crash, not verdict.
Advisory allows the check to flag potential issues without blocking, letting authors
review and either fix or mark as intentional exception.

USAGE.
    py -3 core/scripts/exit1-verdict-check.py              # Scan all core/scripts
    py -3 core/scripts/exit1-verdict-check.py --json       # JSON output
    py -3 core/scripts/exit1-verdict-check.py --file <path>  # Scan single file

EXIT CODES.
    exit 0  — No scripts found documenting exit 1 as verdict (or all hits are exceptions)
    exit 1  — Scripts found documenting exit 1 as verdict (advisory: report, not block)
    exit 2  — Error (bad usage, file not found)

INTENTIONAL EXCEPTIONS.
Scripts that document exit 1 as a verdict but use it for error/crash (not a decision)
should be marked with a comment: # exit1-verdict-exception: <reason>
The check will skip those files.
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import List, Dict, Tuple

# Patterns that indicate exit 1 as a verdict (block, refuse, alert, etc.)
VERDICT_INDICATORS = [
    r'\b(?:exit|return)\s*(?:code)?\s*1\b.*?\b(?:block|refuse|reject|deny|veto|alert|halt)\b',
    r'\b(?:block|refuse|reject|deny|veto|alert|halt)\b.*?\b(?:exit|return)\s*(?:code)?\s*1\b',
    r'exit\s*1\s*[=:]\s*(?:block|refuse|reject|deny|veto|alert|halt)',
    r'\b(?:exit|return)\s*(?:code)?\s*1\b.*?\b(?:would block|conflict|drift|offender|dead link)\b',
]

# Patterns that indicate exit 1 as error/crash (not verdict)
ERROR_INDICATORS = [
    r'(?:error|failure|crash|exception|failed)\s*(?:code|status)?\s*1',
    r'exit\s*1.*?\b(?:error|failure|crash|exception)\b',
    r'\b(?:error|failure|crash|exception)\b.*?exit\s*1',
]

# Exception marker
EXCEPTION_MARKER = r'#\s*exit1-verdict-exception\s*:'


def extract_docstrings_and_comments(filepath: Path) -> List[Tuple[str, str, int]]:
    """Extract module docstring, function docstrings, and header comments."""
    results = []
    try:
        content = filepath.read_text(encoding='utf-8')
        lines = content.split('\n')

        # Header comments (first 50 lines, scan ALL lines for '#' comments —
        # independent of the docstring/import break below, which stops at the
        # first non-comment line and would otherwise hide comments after a
        # module docstring).
        for i, line in enumerate(lines[:50], 1):
            stripped = line.strip()
            if stripped.startswith('#'):
                results.append((stripped, 'header_comment', i))

        # Docstring/import block scan (first 50 lines)
        for i, line in enumerate(lines[:50], 1):
            stripped = line.strip()
            if not stripped.startswith('#') and stripped and not stripped.startswith(('import', 'from', 'def', 'class', '"""', "'''")):
                break

        # AST parsing for docstrings
        tree = ast.parse(content)

        # Module docstring
        if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
            if isinstance(tree.body[0].value.value, str):
                results.append((tree.body[0].value.value, 'module_docstring', 0))

        # Function/class docstrings
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    if isinstance(node.body[0].value.value, str):
                        results.append((node.body[0].value.value, f'{type(node).__name__}:{node.name}', node.body[0].lineno))
    except SyntaxError:
        pass  # Skip files that don't parse

    return results


def check_exit1_verdict(text: str) -> Dict[str, bool]:
    """Check if text documents exit 1 as a verdict vs error."""
    has_verdict = any(re.search(pattern, text, re.IGNORECASE | re.DOTALL) for pattern in VERDICT_INDICATORS)
    has_error = any(re.search(pattern, text, re.IGNORECASE | re.DOTALL) for pattern in ERROR_INDICATORS)
    return {'has_verdict': has_verdict, 'has_error': has_error}


def has_exception_marker(filepath: Path) -> bool:
    """Check if file has an intentional exception marker."""
    try:
        content = filepath.read_text(encoding='utf-8')
        return bool(re.search(EXCEPTION_MARKER, content, re.IGNORECASE))
    except Exception:
        return False


def scan_file(filepath: Path) -> List[Dict]:
    """Scan a single file for exit-1-as-verdict patterns."""
    if has_exception_marker(filepath):
        return []  # Skip files with exception marker

    hits = []
    for text, context, line in extract_docstrings_and_comments(filepath):
        checks = check_exit1_verdict(text)
        if checks['has_verdict'] and not checks['has_error']:
            hits.append({
                'file': str(filepath),
                'context': context,
                'line': line,
                'text_preview': text[:200].replace('\n', ' '),
            })
    return hits


def main():
    parser = argparse.ArgumentParser(description='Advisory check for scripts documenting exit 1 as verdict')
    parser.add_argument('--json', action='store_true', help='Output JSON')
    parser.add_argument('--file', type=str, help='Scan single file instead of all core/scripts')
    args = parser.parse_args()

    if args.file:
        filepath = Path(args.file)
        if not filepath.exists():
            print(f"ERROR: {filepath} not found", file=sys.stderr)
            sys.exit(2)
        py_files = [filepath]
    else:
        scripts_dir = Path('core/scripts')
        if not scripts_dir.exists():
            print(f"ERROR: {scripts_dir} not found", file=sys.stderr)
            sys.exit(2)
        py_files = list(scripts_dir.rglob('*.py'))

    all_hits = []
    for filepath in py_files:
        hits = scan_file(filepath)
        all_hits.extend(hits)

    if args.json:
        print(json.dumps(all_hits, indent=2))
    else:
        if not all_hits:
            print("No scripts found documenting exit 1 as verdict.")
        else:
            print(f"Found {len(all_hits)} script(s) documenting exit 1 as verdict (ADVISORY):")
            for hit in all_hits:
                print(f"  {hit['file']}:{hit['line']} ({hit['context']})")
                print(f"    {hit['text_preview']}")
            print("\nADVISORY: Review these scripts. If exit 1 is intentional (error/crash),")
            print("add '# exit1-verdict-exception: <reason>' to the file to suppress this check.")

    # Exit 1 if hits found (advisory, not blocking)
    sys.exit(1 if all_hits else 0)


if __name__ == '__main__':
    main()
