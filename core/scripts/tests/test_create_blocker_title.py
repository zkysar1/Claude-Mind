"""The Unblock title create-blocker.py files (CREATE_BLOCKER, Step 3).

Until 2026-12-11 the title was "Unblock: " plus the failure reason cut at 47
characters with "..." appended: a cut-off tell (goal-title standard rule 1),
and any id, path or timestamp in the reason went into the title with it (rules
3 and 5, core/config/conventions/goal-titles.md). _unblock_title now fits the
reason through gates.goal_title.compose_title; the description still carries
the full reason.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location("create_blocker_title_mod",
                                               SCRIPT_DIR / "create-blocker.py")
cb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cb)

from gates import goal_title as gt  # noqa: E402

TITLE_ONLY = {"too-long", "cut-off", "goal-id", "pr-number", "hex-id", "date-time",
              "file-path", "pasted-text"}


def test_a_short_reason_is_kept_whole():
    assert cb._unblock_title("remote store unreachable after three retries", "widget-sync") == \
        "Unblock: remote store unreachable after three retries"


def test_a_long_reason_is_cut_on_a_word_boundary_without_an_ellipsis():
    reason = ("Assign and start routes have no path to the scheduler when the export job "
              "retries twice and the importer drops the header row")
    out = cb._unblock_title(reason, "widget-sync")
    assert len(out) <= 80
    assert not out.endswith(("...", "…"))
    kept = out[len("Unblock: "):]
    assert reason.startswith(kept) and reason[len(kept)] == " ", "never mid-word"


def test_ids_and_paths_in_the_reason_stay_out_of_the_title():
    out = cb._unblock_title("ssh exit 255 for g-115-149 on core/scripts/export_runner.py",
                            "widget-sync")
    assert out == "Unblock: ssh exit 255"


@pytest.mark.parametrize("reason", ["", "g-115-149", "PR #12", "2026-12-01T10:15:00"])
def test_a_reason_with_nothing_usable_names_the_skill(reason):
    assert cb._unblock_title(reason, "widget-sync") == "Unblock: clear the widget-sync failure"
    assert cb._unblock_title(reason, "") == "Unblock: clear the blocker"


@pytest.mark.parametrize("reason", [
    "remote store unreachable after three retries",
    "ssh exit 255 for g-115-149 on core/scripts/export_runner.py",
    "VERDICT: REJECT - the importer drops rows (see msg-20260916-174721-alpha-5279)",
    "Credentials expired at 2026-12-01T10:15:00 for the widget-service endpoint",
    " ".join(["word"] * 40),
])
def test_no_title_breaks_a_title_only_rule(reason):
    out = cb._unblock_title(reason, "widget-sync")
    assert out.startswith("Unblock: ")
    assert [f["rule"] for f in gt.check(out, config=dict(gt.DEFAULTS))
            if f["rule"] in TITLE_ONLY] == []


def test_the_goal_payload_uses_it():
    """Pin the call site, so the old inline cut cannot come back beside it."""
    src = (SCRIPT_DIR / "create-blocker.py").read_text(encoding="utf-8")
    assert '"title": _unblock_title(args.failure_reason, args.failure_skill),' in src
    assert '[:47] + "..."' not in src
