"""A script that offers --dry-run must not drop an argument it does not know.

The dropped token can be the preview flag itself, one letter off (`--dryrun`), and then the
call does for real what it was asked to show, with exit status 0. Found one script at a time
so far: aspirations-clear-stale-claims.sh (g-115-5438), wm-prune.sh (g-378-12659), then six
at once on 2026-12-23. This reads every script, so the next one is caught when it is written.

What each script does INSTEAD of dropping is pinned by its own tests, for the six:
test_help_and_unknown_args_act_on_nothing.py and, for worker-ref-consume.sh,
test_worker_ref_drain_hold.py and test_worker_ref_port.py.
"""

import re
from pathlib import Path

import pytest

from _framework_files import framework_files  # noqa: E402

pytestmark = pytest.mark.tree_scanner

CORE = Path(__file__).resolve().parents[2]

_QUOTED = r'"(?:\\.|[^"\\])*"|\'[^\']*\''
# A statement that only says something: a message about a token doesn't handle it.
_SAYS = re.compile(rf'^\s*(?:log|echo|printf|warn|say)\b(?:{_QUOTED}|[^;"\'\n])*(?:;|\n|$)')
_DOES_NOTHING = re.compile(r'^\s*(?:shift(?:\s+1)?|continue|true|:)?\s*;?\s*$')


def _case_blocks(text):
    """The text between `case ... in` and its own `esac`, comments dropped, for every case."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    open_blocks, done = [], []
    for ln in lines:
        if open_blocks and re.match(r"\s*esac\b", ln):
            done.append("\n".join(open_blocks.pop()))
            if open_blocks:
                open_blocks[-1].append("<nested case>")
        elif re.match(r"\s*case\b.*\bin\s*$", ln):
            open_blocks.append([])
        elif open_blocks:
            open_blocks[-1].append(re.sub(r";;\s+#.*$", ";;", ln))
    return done


def _arms(block):
    for piece in block.split(";;"):
        m = re.match(r"\s*\(?([^()]+?)\)(.*)", piece, re.S)
        if m:
            yield [p.strip().strip("\"'") for p in m.group(1).split("|")], m.group(2)


def _drops_an_unknown_flag(block):
    """Whether the arm that receives a flag no other arm names only shifts past it."""
    for patterns, body in _arms(block):
        if {"*", "-*", "--*"} & set(patterns):
            while _SAYS.match(body):
                body = _SAYS.sub("", body, count=1)
            return bool(_DOES_NOTHING.match(body))
    return False


def _preview_loops(text):
    return [b for b in _case_blocks(text) if any("--dry-run" in p for p, _ in _arms(b))]


@pytest.mark.parametrize("catch_all", [
    "*) shift;;",
    "*)\n            # nobody passes anything else\n            shift\n            ;;",
    '*) log "unknown arg: $1; going on" >&2; shift;;',
    "-*) shift ;;\n        *) die \"no such thing: $1\";;",
    "*) ;;",
    "*) :;;  # ignored",
])
def test_the_check_sees_a_loop_that_drops_the_token(catch_all):
    loop = f'case "$1" in\n        --dry-run) DRY=1; shift;;  # (a preview)\n        {catch_all}\n    esac\n'
    assert [_drops_an_unknown_flag(b) for b in _preview_loops(loop)] == [True]


@pytest.mark.parametrize("catch_all", [
    "*) echo \"unknown: $1\" >&2; exit 2;;",
    "-*) refuse \"$1\";;\n        *) shift;;",
    '*) IDS+=("$1"); shift;;',
    '*) die "Unknown argument: $1";;',
])
def test_the_check_passes_a_loop_that_handles_the_token(catch_all):
    loop = f'case "$1" in\n        -n|--dry-run) DRY=1; shift;;\n        {catch_all}\n    esac\n'
    assert [_drops_an_unknown_flag(b) for b in _preview_loops(loop)] == [False]


def test_no_script_with_a_preview_drops_an_argument_it_does_not_know():
    seen, dropping = set(), []
    for path in framework_files(CORE.parent, ("core",), ".sh"):
        if "tests" in path.relative_to(CORE).parts:
            continue
        loops = _preview_loops(path.read_text(encoding="utf-8", errors="replace"))
        if loops:
            seen.add(path.name)
        dropping += [path.relative_to(CORE).as_posix() for b in loops if _drops_an_unknown_flag(b)]
    assert {"wm-prune.sh", "worker-ref-consume.sh", "release.sh"} <= seen, sorted(seen)
    assert dropping == [], (
        "a mistyped --dry-run runs these for real; refuse what the script does not know "
        "(argv_strict_refuse_unknown in core/scripts/_argv_strict.sh)")
