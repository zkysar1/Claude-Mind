#!/usr/bin/env python3
"""lock-symmetry-lint CLI: a shim over _lock_symmetry_lint.py, the engine the daemon's hook endpoint shares ( u31)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _lock_symmetry_lint import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
