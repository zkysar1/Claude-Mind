"""test_wrapper_no_discard_rt_call_response.py -- no wrapper discards its own rt_call response ().

guard-989 forbids a CALLER sending a governed-store write wrapper's output to /dev/null; nothing caught
the WRAPPER doing it to its own rt_call. meta-log-append.sh did (g-115-3534), and meta-set.sh and
wm-set.sh still did. The check g-115-3542 first suggested was a single-line grep, which cannot match the
real shape: the defect was written as a backslash continuation. This predicate joins continuations first,
and the negative control proves it fails on the pre-fix meta-log-append.sh content.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = CORE_SCRIPTS.parent.parent
PRE_FIX_SHA = "f148308b6"
_JOIN = re.compile(r"\\\s*\n\s*")
_DISCARD = re.compile(r"rt_call\s+POST\s+[^\n|]*--body-string[^\n|]*>\s*/dev/null")


def discards(text: str) -> int:
    return len(_DISCARD.findall(_JOIN.sub(" ", text)))


def _have_pre_fix_history() -> bool:
    r = subprocess.run(["git", "cat-file", "-e", f"{PRE_FIX_SHA}^"], cwd=REPO,
                       capture_output=True, text=True, timeout=60)
    return r.returncode == 0


needs_history = pytest.mark.skipif(not _have_pre_fix_history(),
                                   reason="pre-fix commit absent from this checkout's git history")


@needs_history
def test_negative_control_pre_fix_meta_log_append_is_caught():
    r = subprocess.run(["git", "show", f"{PRE_FIX_SHA}^:core/scripts/meta-log-append.sh"],
                       cwd=REPO, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert discards(r.stdout) == 2


@needs_history
def test_single_line_form_would_have_missed_it():
    r = subprocess.run(["git", "show", f"{PRE_FIX_SHA}^:core/scripts/meta-log-append.sh"],
                       cwd=REPO, capture_output=True, text=True, timeout=60)
    assert len(_DISCARD.findall(r.stdout)) == 0


def test_no_wrapper_discards_its_rt_call_response():
    hits = {p.name: discards(p.read_text(encoding="utf-8")) for p in sorted(CORE_SCRIPTS.glob("*.sh"))}
    assert {k: v for k, v in hits.items() if v} == {}


def test_meta_set_and_wm_set_surface_the_ack():
    meta = (CORE_SCRIPTS / "meta-set.sh").read_text(encoding="utf-8")
    wm = (CORE_SCRIPTS / "wm-set.sh").read_text(encoding="utf-8")
    assert meta.count('RESP="$(rt_call POST /v1/meta/yaml/set') == 2
    assert 'WM_SET_RESP="$(rt_call POST /v1/wm/set' in wm
    for s in (meta, wm):
        # Bytes on stdin: Git Bash has no /dev/stdin, and text=True would send CRLF on Windows.
        r = subprocess.run([BASH, "-n"], input=s.encode("utf-8"), capture_output=True)
        assert r.returncode == 0, r.stderr
