#!/usr/bin/env python3
"""Start of the hook dispatcher slot: import the engine and run it (hook-dispatcher.sh starts this file).

A script named on the command line is compiled from its source on every start; an imported module runs from the
bytecode cached beside it. The engine, hook_dispatch.py, is the long file, so the slot starts this short one and
imports it.

``--note-python`` as the first argument (hook-dispatcher.sh on Windows, when it came through the ``py`` launcher): once
the call is answered the engine writes down which interpreter this is, and the next call starts it without the launcher.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:  # -P and PYTHONSAFEPATH leave the script's folder off the path
    sys.path.insert(0, _HERE)

import hook_dispatch  # noqa: E402

_note = sys.argv[1:2] == ["--note-python"]
if _note:
    del sys.argv[1]
_code = hook_dispatch.main()
if _note:
    try:
        hook_dispatch.note_interpreter()
    except Exception:  # noqa: BLE001 -- the call is answered; an engine from before the note has no such function
        pass
sys.exit(_code)
