"""hypothesis-landed-channel-sweep: an active hypothesis naming a completed goal or an existing deposit is flagged; one naming only
open or unread goals is not. The daemon reads are replaced by plain functions, so nothing here touches a store."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "hypothesis-landed-channel-sweep.py"
spec = importlib.util.spec_from_file_location("landed_sweep", SCRIPT)
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)


def hyp(hid, channel="", claim="", **more):
    return dict({"id": hid, "stage": "active", "resolves_by": "2027-01-01", "claim": claim, "measurement_channel": channel}, **more)


def run(records, statuses, carrying=None, deposits=()):
    return sw.scan(records, lambda g: statuses.get(g, []), lambda h: (carrying or {}).get(h, []), lambda p: p in deposits)


def test_a_hypothesis_naming_a_completed_goal_is_flagged_with_its_review_goal_state():
    flagged, counts = run([hyp("h1", "the play run of g-350-486")], {"g-350-486": ["completed"]})
    assert [e["hypothesis_id"] for e in flagged] == ["h1"]
    assert flagged[0]["landed_goals"] == [{"goal_id": "g-350-486", "status": "completed"}]
    assert flagged[0]["review_goal"] == "none" and counts["with_named"] == 1


def test_a_hypothesis_naming_only_an_open_goal_is_not_flagged():  # the negative control
    flagged, counts = run([hyp("h2", "read after g-350-478")], {"g-350-478": ["pending"]})
    assert flagged == [] and counts["with_named"] == 1


def test_an_existing_deposit_flags_and_a_missing_one_does_not():
    rec = hyp("h3", "deposit audit-reports/g-1-1/live-run, then audit-reports/g-1-1/other.")
    flagged, _ = run([rec], {}, deposits=("audit-reports/g-1-1/live-run",))
    assert flagged[0]["deposits_present"] == ["audit-reports/g-1-1/live-run"]
    assert flagged[0]["deposits_missing"] == ["audit-reports/g-1-1/other"]
    assert run([rec], {})[0] == []


def test_the_filer_goal_is_not_a_named_goal():
    flagged, counts = run([hyp("h4", "filed by g-9-9", source_goal="g-9-9")], {"g-9-9": ["completed"]})
    assert flagged == [] and counts["with_named"] == 0


def test_an_unread_goal_is_reported_and_never_counted_as_landed():
    flagged, counts = sw.scan([hyp("h5", "g-5-5")], lambda g: None, lambda h: [], lambda p: False)
    assert flagged == [] and counts["unread_goals"] == ["g-5-5"]


def test_a_goal_the_store_does_not_hold_is_unknown_not_open():
    flagged, _ = run([hyp("h6", "g-6-6 and g-7-7")], {"g-7-7": ["completed"]})
    assert {g["goal_id"]: g["status"] for g in flagged[0]["other_named_goals"]} == {"g-6-6": "unknown"}


def test_review_goal_states():
    rec = hyp("h7", "g-7-7")
    st = {"g-7-7": ["completed"]}
    assert run([rec], st, {"h7": [("g-8-8", "pending")]})[0][0]["review_goal"] == "pending"
    assert run([rec], st, {"h7": [("g-8-8", "completed")]})[0][0]["review_goal"] == "closed"
    unread = sw.scan([rec], lambda g: ["completed"], lambda h: None, lambda p: False)[0][0]
    assert unread["review_goal"] == "unread"


def test_an_evicted_tombstone_row_reads_its_terminal_status():
    assert sw._row_status({"disposition": "evicted", "terminal_status": "completed"}) == "completed"
    assert sw._row_status({"status": "pending"}) == "pending"
    assert sw._row_status({}) == "unknown"
