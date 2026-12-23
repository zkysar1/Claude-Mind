"""assumption-record.py: the sq-016 spark's two writes in one call (LLM-reduction item 422).

The sq-016 handler had the model type the reasoning-bank record and the micro-hypothesis JSON by
hand, pipe each to its wrapper, and count the spark as fired from what it believed it wrote.
These tests pin the script that replaces that: the same fields through the same wrappers, every
gap named before any call, a wrapper's refusal passed through word for word, the two writes
independent, and `fired` true only for a write that reads back. The wrappers are an injected fake
that keeps its own little stores, so nothing here reaches a daemon or a governed store.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("assumption_record", CORE_SCRIPTS / "assumption-record.py")
ar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ar)

HANDLER = PROJECT_ROOT / "core" / "config" / "spark-handlers" / "sq-016.md"
REFUSAL = '{"error": "near_duplicate", "detail": "strengthen rb-77 instead"}'


def argv(kind="inherited", outcome="succeeded", **over):
    flags = {
        "--goal": "g-042-07", "--category": "infrastructure", "--kind": kind, "--outcome": outcome,
        "--assumption": "the health check interval is fixed at 30s",
        "--when-to-use": "when a change touches the auth cache refresh",
        "--ground-truth": "read the interval from the deployed config",
        "--condition": "the interval is tuned per region",
    }
    flags.update(over)
    out = []
    for key, value in flags.items():
        if value is None:
            continue
        out += [key] if value is True else [key, value]
    return out


class Fake:
    """The four wrappers, with just enough store behaviour to read back what they were sent."""

    def __init__(self, fail=None, rb_reply=None, rb_read=None, wm_read=None):
        self.calls, self.fail = [], dict(fail or {})
        self.rb, self.wm = {}, []
        self.rb_reply, self.rb_read, self.wm_read = rb_reply, rb_read, wm_read

    def names(self):
        return [c[0] for c in self.calls]

    def writes(self):
        return [n for n in self.names() if n in ("reasoning-bank-add.sh", "wm-append.sh")]

    def __call__(self, script, args, stdin):
        self.calls.append((script, list(args), stdin))
        if script in self.fail:
            rc, err = self.fail[script]
            return rc, "", err
        if script == "reasoning-bank-add.sh":
            rec = dict(json.loads(stdin), id=f"rb-{900 + len(self.rb)}")
            self.rb[rec["id"]] = rec
            return 0, self.rb_reply if self.rb_reply is not None else json.dumps(rec, indent=2), \
                "[category_label_advise] advisory\n"
        if script == "reasoning-bank-read.sh":
            if self.rb_read is not None:
                return self.rb_read
            rec = self.rb.get(args[1])
            return (0, json.dumps(rec), "") if rec else (1, "", '{"error": "not_found"}')
        if script == "wm-append.sh":
            assert args == ["micro_hypotheses"]
            self.wm.append(json.loads(stdin))
            return 0, "", "[wm-append] OK: appended to 'micro_hypotheses'. Nothing to fix.\n"
        if script == "wm-read.sh":
            assert args == ["micro_hypotheses", "--json"]
            return self.wm_read if self.wm_read is not None else (0, json.dumps(self.wm), "")
        raise AssertionError(f"unexpected wrapper {script}")


def run(fake, args, capsys):
    rc = ar.main(args, runner=fake)
    cap = capsys.readouterr()
    return rc, json.loads(cap.out), cap.err


def test_inherited_files_only_the_rb_entry_with_todays_fields(capsys):
    fake = Fake()
    rc, out, err = run(fake, argv("inherited", "failed"), capsys)
    assert rc == 0 and fake.writes() == ["reasoning-bank-add.sh"]
    assert fake.names() == ["reasoning-bank-add.sh", "reasoning-bank-read.sh"]
    sent = json.loads(fake.calls[0][2])
    assert sent == {
        "title": "Assumption: the health check interval is fixed at 30s",
        "type": "failure", "category": "infrastructure",
        "content": ("Goal g-042-07 used this assumption without verification: the health check "
                    "interval is fixed at 30s. The approach did not succeed, but the assumption "
                    "remains unverified. Ground truth check: read the interval from the deployed "
                    "config."),
        "applies_to": "any", "when_to_use": "when a change touches the auth cache refresh",
        "source_goal": "g-042-07", "source_horizon": "micro",
        "tags": ["first-principles", "inherited-assumption"],
    }
    assert "id" not in sent and "created" not in sent  # the store sets both
    assert out["rb"] == "rb-900" and out["micro_hyp"].startswith("skipped") and out["fired"] is True
    assert "[category_label_advise] advisory" in err  # the wrapper's stderr is relayed


def test_untested_on_a_failed_goal_files_only_the_rb_entry(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("untested", "failed"), capsys)
    assert rc == 0 and fake.writes() == ["reasoning-bank-add.sh"] and out["fired"] is True


def test_untested_on_a_goal_that_succeeded_files_both_in_order(capsys):
    fake = Fake()
    rc, out, err = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 0 and fake.writes() == ["reasoning-bank-add.sh", "wm-append.sh"]
    assert "The approach did succeed" in json.loads(fake.calls[0][2])["content"]
    assert fake.wm == [{
        "claim": ("Goal g-042-07 succeeded despite untested assumption: the health check interval "
                  "is fixed at 30s. This assumption may fail when the interval is tuned per region."),
        "confidence": 0.40, "source_goal": "g-042-07", "source_step": "sq-016", "horizon": "session",
        "resolves_when": ("next infrastructure goal that relies on the health check interval is "
                          "fixed at 30s: observe whether it fails under the interval is tuned per region"),
        "consumer": ("reasoning-bank entry under infrastructure gating future reliance on the health "
                     "check interval is fixed at 30s if it fails"),
    }]
    assert out["micro_hyp"] == "ok" and out["fired"] is True and len(out["log"]) == 2
    assert "[wm-append] OK: appended" in err


def test_covered_by_files_no_rb_entry_and_needs_no_rb_wording(capsys):
    fake = Fake()
    args = argv("inherited", "succeeded", **{"--covered-by": "rb-77", "--when-to-use": None,
                                             "--ground-truth": None})
    rc, out, _ = run(fake, args, capsys)
    assert rc == 0 and fake.calls == []
    assert out["rb"] == "skipped (covered by rb-77)" and out["fired"] is False


def test_covered_by_still_files_the_micro_hypothesis(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("untested", "succeeded", **{"--covered-by": "rb-77"}), capsys)
    assert rc == 0 and fake.writes() == ["wm-append.sh"] and out["fired"] is True


def test_no_micro_hyp_files_only_the_rb_entry_and_needs_no_condition(capsys):
    fake = Fake()
    args = argv("untested", "succeeded", **{"--condition": None, "--no-micro-hyp": True})
    rc, out, _ = run(fake, args, capsys)
    assert rc == 0 and fake.writes() == ["reasoning-bank-add.sh"]
    assert out["micro_hyp"] == "skipped (--no-micro-hyp)"


def test_missing_condition_exits_2_with_no_call(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("untested", "succeeded", **{"--condition": None}), capsys)
    assert rc == 2 and fake.calls == [] and out["result"] == "refused"
    assert any(e.startswith("--condition: required") for e in out["errors"])


def test_every_gap_is_named_at_once(capsys):
    fake = Fake()
    args = ["--kind", "verified", "--outcome", "maybe", "--covered-by", "guard-3"]
    rc, out, _ = run(fake, args, capsys)
    joined = "\n".join(out["errors"])
    assert rc == 2 and fake.calls == []
    for name in ("--goal: required", "--category: required", "--assumption: required",
                 "--kind: 'verified'", "--outcome: 'maybe'", "--covered-by: 'guard-3'"):
        assert name in joined


def test_a_refused_rb_write_still_sends_the_micro_hypothesis_and_exits_3(capsys):
    stderr = REFUSAL + "\n"
    fake = Fake(fail={"reasoning-bank-add.sh": (1, stderr)})
    rc, out, err = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 3 and fake.writes() == ["reasoning-bank-add.sh", "wm-append.sh"]
    assert out["rb"] == "refused" and out["micro_hyp"] == "ok" and out["fired"] is True
    assert out["refusals"] == [{"write": "rb", "script": "reasoning-bank-add.sh", "rc": 1,
                                "stderr": stderr, "stdout": ""}]
    assert REFUSAL in err  # word for word on stderr too


def test_a_second_run_after_one_refusal_never_repeats_the_write_that_landed(capsys):
    fake = Fake(fail={"reasoning-bank-add.sh": (1, REFUSAL)})
    _, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert "--no-micro-hyp" in out["next"] and "--covered-by" not in out["next"]
    fake = Fake(fail={"wm-append.sh": (1, "Error: refused\n")})
    _, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert "--covered-by rb-900" in out["next"] and "--no-micro-hyp" not in out["next"]
    fake = Fake(fail={"reasoning-bank-add.sh": (1, REFUSAL)})
    _, out, _ = run(fake, argv("inherited", "failed"), capsys)
    assert out["next"] == "act on the wrapper's words, then run the call again"


@pytest.mark.parametrize("script,key", [("reasoning-bank-add.sh", "rb"),
                                        ("wm-append.sh", "micro_hyp")])
def test_a_write_that_got_no_reply_is_unconfirmed_not_refused(script, key, capsys):
    # The wrappers exit non-zero for a lost reply too, and the write may still land: calling
    # that a refusal invites a second run and a second copy ().
    err = "[runtime] WRITE OUTCOME UNKNOWN: POST /v1/x got no reply (curl exit 28).\n"
    fake = Fake(fail={script: (1, err)})
    rc, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 4 and out[key] == "unknown" and "refusals" not in out
    assert out["unconfirmed"] == [{"write": key, "detail": f"{script} got no reply"}]
    assert out["next"].startswith("do not run this call again")
    assert fake.writes() == ["reasoning-bank-add.sh", "wm-append.sh"]  # each sent once
    assert out["fired"] is True  # the other write was confirmed


def test_a_wrapper_that_never_answers_is_a_lost_reply(monkeypatch):
    def hang(*_a, **kw):
        assert kw["timeout"] == ar.TIMEOUT_S
        raise ar.subprocess.TimeoutExpired("bash", kw["timeout"])
    monkeypatch.setattr(ar.subprocess, "run", hang)
    rc, out, err = ar.run_wrapper("wm-append.sh", [ar.SLOT], "{}")
    assert rc != 0 and out == "" and ar.NO_REPLY in err


def test_a_refused_only_write_is_never_a_confident_false(capsys):
    fake = Fake(fail={"reasoning-bank-add.sh": (3, "refused: researcher subagent\n")})
    rc, out, _ = run(fake, argv("inherited", "failed"), capsys)
    assert rc == 3 and out["rb"] == "refused" and out["fired"] == "unknown"
    assert out["refusals"][0]["rc"] == 3


def test_a_refused_micro_hypothesis_passes_wm_appends_words_through(capsys):
    msg = "Error: slot micro_hypotheses refused: knowledge says no\n"
    fake = Fake(fail={"wm-append.sh": (1, msg)})
    rc, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 3 and out["rb"] == "rb-900" and out["micro_hyp"] == "refused"
    assert out["refusals"][0]["stderr"] == msg and "wm-read.sh" not in fake.names()


@pytest.mark.parametrize("reply,read", [
    ("not json at all", None),
    (json.dumps({"title": "Assumption: x"}), None),                    # no id in the reply
    (None, (1, "", "curl: (7) connection refused")),                    # read-back failed
    (None, (0, json.dumps({"id": "rb-900", "title": "another record"}), "")),  # not ours
])
def test_an_unconfirmed_rb_write_reports_unknown_and_is_not_resent(reply, read, capsys):
    fake = Fake(rb_reply=reply, rb_read=read)
    rc, out, _ = run(fake, argv("inherited", "failed"), capsys)
    assert rc == 4 and out["rb"] == "unknown" and out["fired"] == "unknown"
    assert fake.writes() == ["reasoning-bank-add.sh"] and "next" in out
    assert out["unconfirmed"][0]["write"] == "rb"


def test_an_unconfirmed_micro_hypothesis_reports_unknown_but_a_confirmed_rb_fires(capsys):
    fake = Fake(wm_read=(0, "[]", ""))
    rc, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 4 and out["rb"] == "rb-900" and out["micro_hyp"] == "unknown"
    assert out["fired"] is True and fake.writes().count("wm-append.sh") == 1


def test_unknown_outranks_a_refusal_in_the_exit_code(capsys):
    fake = Fake(fail={"reasoning-bank-add.sh": (1, REFUSAL)}, wm_read=(1, "", "no daemon"))
    rc, out, _ = run(fake, argv("untested", "succeeded"), capsys)
    assert rc == 4 and out["fired"] == "unknown" and out["refusals"] and out["unconfirmed"]


def test_non_ascii_in_the_micro_hypothesis_is_refused_before_any_call(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("untested", "succeeded", **{"--condition": "the cache is \u2014 cold"}),
                     capsys)
    assert rc == 2 and fake.calls == [] and "non-ASCII" in out["errors"][0]


def test_non_ascii_is_fine_when_only_the_rb_entry_is_written(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("inherited", "failed", **{"--assumption": "caf\u00e9 cache is warm"}),
                     capsys)
    assert rc == 0 and "caf\u00e9" in json.loads(fake.calls[0][2])["title"]


def test_dry_run_prints_both_bodies_and_calls_nothing(capsys):
    fake = Fake()
    rc, out, _ = run(fake, argv("untested", "succeeded", **{"--dry-run": True}), capsys)
    assert rc == 0 and fake.calls == [] and out["result"] == "dry-run"
    assert out["rb"]["source_horizon"] == "micro" and out["micro_hyp"]["source_step"] == "sq-016"


def test_wrapper_follows_the_repo_pattern():
    sh = (CORE_SCRIPTS / "assumption-record.sh").read_text(encoding="utf-8")
    lines = sh.splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    body = [ln for ln in lines[1:] if not ln.startswith("#")]
    assert body == ['set -euo pipefail',
                    'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                    'cd "$PROJECT_ROOT"',
                    'source "$CORE_ROOT/scripts/_platform.sh"',
                    'exec python3 "$CORE_ROOT/scripts/assumption-record.py" "$@"']


def test_the_handler_makes_the_call_and_no_longer_types_the_bodies():
    text = HANDLER.read_text(encoding="utf-8")
    assert "Bash: assumption-record.sh --goal" in text
    assert "When sq-016" in text  # the SQH pairing anchor
    for gone in ("reasoning-bank-add.sh:", '"source_step":"sq-016"', "source_horizon: micro"):
        assert gone not in text
    assert "fired: true" in text
