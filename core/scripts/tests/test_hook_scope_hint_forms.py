"""The early-exit hint of a hook launcher never turns a path away for how it is written ().

context-reads.py judges the RESOLVED path: dot segments and doubled separators folded, a relative path set on its own folder and,
on a file system that is blind to case, any spelling of a name. A Windows host also opens the same file for a name ending in a dot
or a space, a short name and a stream suffix after a name. A hint that stands in front of context-reads.py goes by the text of
the path, so it has to send every such form on. Each function is taken from its launcher as it is written and run by bash from a file: a script
handed to bash as an argument is re-parsed by the msys runtime on a Windows box and does not arrive as written.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import BASH  # noqa: E402

# launcher -> a path in its scope, written as plainly as a path can be
SUPERSET_HINTS = {"context-reads-gate.sh": "/r/core/config/a.md", "pre-edit-context-gate.sh": "/r/core/config/a.md",
                  "context-reads-invalidate.sh": "/w/knowledge/tree/a.md"}


def hint_answers(hook, paths, folder):
    """What the launcher's own _in_scope_hint says of each path: True where the launcher goes on."""
    assert BASH, "no bash on this box"
    text = (SCRIPTS / hook).read_text(encoding="utf-8")
    found = re.search(r"^_in_scope_hint\(\) \{\n.*?^\}\n", text, re.M | re.S)
    assert found, f"{hook}: no _in_scope_hint() function"
    script = folder / (hook + ".hint.sh")
    script.write_bytes((found.group(0) + 'while IFS= read -r p; do if _in_scope_hint "$p"; then echo 1; else echo 0; fi; done\n').encode("utf-8"))
    done = subprocess.run([BASH, script.as_posix()], input=("\n".join(paths) + "\n").encode("utf-8"), capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr
    rows = done.stdout.decode("utf-8").split("\n")[:-1]
    assert len(rows) == len(paths), f"{len(rows)} answers for {len(paths)} paths"
    return [row == "1" for row in rows]


@pytest.mark.parametrize("hook", sorted(SUPERSET_HINTS))
def test_a_hint_never_turns_a_path_away_for_how_it_is_written(hook, tmp_path):
    plain = SUPERSET_HINTS[hook]
    head, _, rest = plain[1:].partition("/")
    first, _, more = rest.partition("/")
    forms = [plain, plain.upper(), plain.title(), "C:" + plain, "c:" + plain.replace("/", "\\"),
             f"/{head}/{first}//{more}", f"/{head}/{first}/./{more}", f"/{head}/{first}/x/../{more}",
             f"/{head}/{first}/x/../{more}".replace("/", "\\"), "a.md", "./a.md", "../a.md", "sub\\a.md", "C:a.md", plain + "/..", "//?/C:" + plain,
             f"/{head}/{first}./{more}", f"/{head}/{first} /{more}", f"/{head}/{first[:6].upper()}~1/{more}",
             f"/{head}/{first}::$INDEX_ALLOCATION/{more}", f"C:/{head}/{first}:$I30:$INDEX_ALLOCATION/{more}"]
    assert hint_answers(hook, forms, tmp_path) == [True] * len(forms)
    turned_away = ["/tmp/outside/readme.txt", "C:\\tmp\\outside\\readme.txt", "/r/product/src/a.py",
                   "C:/Program Files/out side/read me.v2.txt", "/tmp/.hidden/a.b/c"]     # the control: a dot or a space INSIDE a name is plain
    assert hint_answers(hook, turned_away, tmp_path) == [False] * len(turned_away)
