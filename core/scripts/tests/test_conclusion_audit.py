"""Tests for conclusion-audit.py (the conclusions WM slot: audit, stats, resolve, extend)."""

import importlib.util
import json
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "conclusion-audit.py"
_spec = importlib.util.spec_from_file_location("conclusion_audit", SCRIPT)
ca = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ca)

NOW = datetime(2026, 12, 18, 12, 0, 0)


class FakeRuntime:
    """Stands in for wm-read / wm-set on the conclusions slot; never touches live WM."""

    def __init__(self, conclusions=None, raw=None, read_rc=0, set_rc=0):
        self.raw = raw if raw is not None else json.dumps(conclusions)
        self.read_rc, self.set_rc = read_rc, set_rc
        self.written = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        if "wm-read.sh" in j:
            return self.read_rc, self.raw + "\n", "daemon down" if self.read_rc else ""
        if "wm-set.sh conclusions" in j:
            self.written.append(json.loads(stdin))
            return self.set_rc, "", "refused" if self.set_rc else ""
        raise AssertionError(j)


def conc(cid, reverify="2026-12-18T11:30:00", blocks=("g-1-01",), weights=(1, 1), outcome=None, **kw):
    d = {"id": cid, "type": "negative", "conclusion": "X is down", "blocks_goals": list(blocks),
         "evidence": [{"signal": "s%d" % i, "weight": w} for i, w in enumerate(weights)],
         "reverify_at": reverify, "outcome": outcome}
    d.update(kw)
    return d


def call(fake, *argv, capsys):
    assert ca.main(list(argv), run=fake, now=NOW) == 0
    return json.loads(capsys.readouterr().out)


def test_due_is_open_blocking_and_past_reverify(capsys):
    fake = FakeRuntime([conc("a"), conc("b", reverify="2026-12-18T12:30:00"),
                        conc("c", blocks=()), conc("d", outcome="correct")])
    out = call(fake, "audit", capsys=capsys)
    assert [c["id"] for c in out["due"]] == ["a"] and out["open_blocking"] == 2


def test_reverify_exactly_now_is_due(capsys):
    out = call(FakeRuntime([conc("a", reverify="2026-12-18T12:00:00")]), "audit", capsys=capsys)
    assert [c["id"] for c in out["due"]] == ["a"]


def test_legacy_re_verify_at_is_read(capsys):
    c = conc("a")
    c["re_verify_at"] = c.pop("reverify_at")
    out = call(FakeRuntime([c]), "audit", capsys=capsys)
    assert out["due"][0]["reverify_at"] == "2026-12-18T11:30:00"


def test_weak_is_fewer_than_two_real_signals(capsys):
    fake = FakeRuntime([conc("a", reverify="2026-12-19T00:00:00", weights=(1, 0)),
                        conc("b", reverify="2026-12-19T00:00:00", weights=(1, 1)),
                        conc("c", reverify="2026-12-19T00:00:00", weights=(0, 0), blocks=())])
    out = call(fake, "audit", capsys=capsys)
    assert [c["id"] for c in out["weak"]] == ["a"] and out["weak"][0]["real_signals"] == 1
    assert out["due"] == []


def test_unparseable_reverify_is_reported_not_due(capsys):
    out = call(FakeRuntime([conc("a", reverify="soon")]), "audit", capsys=capsys)
    assert out["due"] == [] and out["unparsed_reverify"] == ["a"]


def test_empty_slot(capsys):
    out = call(FakeRuntime(raw="null"), "audit", capsys=capsys)
    assert out == {"open_blocking": 0, "due": [], "weak": []}


def test_unreadable_slot_is_an_error(capsys):
    assert "error" in call(FakeRuntime(read_rc=1, raw=""), "stats", capsys=capsys)


def test_non_list_slot_is_an_error(capsys):
    assert "not a list" in call(FakeRuntime(raw='{"a": 1}'), "audit", capsys=capsys)["error"]


def test_stats_tally(capsys):
    fake = FakeRuntime([conc("a", weights=(1, 1)), conc("b", weights=(1, 0), outcome="correct"),
                        conc("c", weights=(0,), outcome="wrong", outcome_source="probe answered", type="positive")])
    out = call(fake, "stats", capsys=capsys)
    assert (out["total"], out["negative"], out["correct"], out["wrong"], out["pending"]) == (3, 2, 1, 1, 1)
    assert out["avg_signals"] == 1.0
    assert out["wrong_conclusions"] == [{"id": "c", "conclusion": "X is down", "outcome_source": "probe answered"}]


def test_resolve_writes_the_whole_list_back(capsys):
    fake = FakeRuntime([conc("a"), conc("b")])
    out = call(fake, "resolve", "--id", "b", "--outcome", "wrong", "--source", "re-probe ok", capsys=capsys)
    assert out["written"]
    written = fake.written[0]
    assert [c["id"] for c in written] == ["a", "b"] and written[0]["outcome"] is None
    assert written[1]["outcome"] == "wrong" and written[1]["outcome_source"] == "re-probe ok"
    assert written[1]["resolved_at"] == "2026-12-18T12:00:00"


def test_extend_moves_reverify_and_drops_the_legacy_name(capsys):
    c = conc("a")
    c["re_verify_at"] = c.pop("reverify_at")
    fake = FakeRuntime([c])
    out = call(fake, "extend", "--id", "a", capsys=capsys)
    assert out["written"] and fake.written[0][0]["reverify_at"] == "2026-12-18T12:30:00"
    assert "re_verify_at" not in fake.written[0][0]


def test_unknown_id_writes_nothing(capsys):
    fake = FakeRuntime([conc("a")])
    out = call(fake, "extend", "--id", "zz", capsys=capsys)
    assert out["written"] is False and fake.written == []


def test_duplicate_id_writes_nothing(capsys):
    fake = FakeRuntime([conc("a"), conc("a")])
    assert "2 conclusions" in call(fake, "resolve", "--id", "a", "--outcome", "correct", capsys=capsys)["error"]
    assert fake.written == []


def test_dry_run_writes_nothing(capsys):
    fake = FakeRuntime([conc("a")])
    out = call(fake, "resolve", "--id", "a", "--outcome", "correct", "--dry-run", capsys=capsys)
    assert out["dry_run"] and fake.written == [] and out["conclusion"]["outcome"] == "correct"


def test_failed_write_is_reported(capsys):
    out = call(FakeRuntime([conc("a")], set_rc=1), "extend", "--id", "a", capsys=capsys)
    assert out["written"] is False and out["error"] == "refused"


def test_record_and_audit_agree_on_the_field_name():
    src = (SCRIPT.parent / "conclusion-record.py").read_text(encoding="utf-8")
    assert '"reverify_at"' in src
