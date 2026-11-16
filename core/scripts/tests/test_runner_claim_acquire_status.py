""": a fail-open acquire verdict takes a second look before the reducer path.

decide() proceeds on every acquire rc it cannot read as a refusal. That keeps a
transient daemon fault from idling the box that should run the reducer
(test_runner_claim_acquire_verdict.py pins it), and it sent a worker box down the
reducer path beside the live holder: on a worker box, 2026-10-29, a bare /start relaunch
wrote a reducer manifest while another box held a LIVE claim the whole time, and only
the self-fence stopped it. Which rc that box saw is unmeasured, so this pins the
remedy for every fail-open rc, not for one value.

refine_fail_open() asks reducer_self_fence.live_holder_elsewhere() (one read-only
runner-claim status call, already used by recovery) and joins as a worker only on
positive evidence of a LIVE claim on ANOTHER machine. Every other answer keeps the
fail-open PROCEED. The wiring tests drive main(), the function the verdict script
execs, because a second-look function nobody calls fixes nothing.
"""
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import reducer_self_fence  # noqa: E402
import runner_claim_acquire as rca  # noqa: E402


class _Lookup:
    """A holder lookup that counts its calls."""

    def __init__(self, holder):
        self.holder, self.calls = holder, 0

    def __call__(self):
        self.calls += 1
        return self.holder


def _refine(rc, holder, reducer_only=False):
    lookup = _Lookup(holder)
    verdict, reason = rca.decide(rc, reducer_only=reducer_only)
    return rca.refine_fail_open(verdict, reason, rc, lookup, reducer_only=reducer_only), lookup


@pytest.mark.parametrize("rc", [1, "1", 3, 5, 137])
def test_a_failed_acquire_beside_a_live_holder_elsewhere_joins_as_a_worker(rc):
    (verdict, reason), lookup = _refine(rc, "box-b")
    assert verdict == rca.JOIN_AS_WORKER and lookup.calls == 1
    assert "'box-b'" in reason and "not this machine" in reason


def test_reducer_only_refuses_instead_of_joining():
    (verdict, reason), _ = _refine(1, "box-b", reducer_only=True)
    assert verdict == rca.REFUSE and "--reducer-only" in reason


def test_an_unreadable_rc_is_not_a_successful_acquire():
    (verdict, _), lookup = _refine(None, "box-b")
    assert verdict == rca.JOIN_AS_WORKER and lookup.calls == 1


@pytest.mark.parametrize("rc", [1, None])
def test_no_live_holder_elsewhere_keeps_the_fail_open_proceed(rc):
    """None covers no live claim, this box holding it, and a status call that
    cannot answer: none of them is evidence of a reducer elsewhere."""
    (verdict, reason), lookup = _refine(rc, None)
    assert verdict == rca.PROCEED and lookup.calls == 1
    assert "failing open" in reason


@pytest.mark.parametrize("rc,expected", [(0, rca.PROCEED), (4, rca.JOIN_AS_WORKER), (2, rca.HALT)])
def test_a_verdict_decide_already_settled_is_left_alone_and_costs_no_status_call(rc, expected):
    (verdict, _), lookup = _refine(rc, "box-b")
    assert verdict == expected and lookup.calls == 0


def test_main_prints_the_refined_verdict(capsys):
    lookup = _Lookup("box-b")
    assert rca.main(["1"], holder_lookup=lookup) == 0
    out, err = capsys.readouterr()
    assert out.strip() == rca.JOIN_AS_WORKER and lookup.calls == 1
    assert "'box-b'" in err


def test_main_on_a_successful_acquire_never_asks(capsys):
    lookup = _Lookup("box-b")
    rca.main(["0"], holder_lookup=lookup)
    assert capsys.readouterr().out.strip() == rca.PROCEED and lookup.calls == 0


def test_main_reaches_the_live_holder_check_by_default(monkeypatch, capsys):
    """The wiring the verdict script runs: no lookup injected, so main() must call
    reducer_self_fence.live_holder_elsewhere for the bound agent."""
    seen = []

    def fake(agent, scripts_dir, env_path, **kwargs):
        seen.append((agent, Path(scripts_dir), Path(env_path)))
        return "box-b"

    monkeypatch.setattr(reducer_self_fence, "live_holder_elsewhere", fake)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rca.main(["1"])
    assert capsys.readouterr().out.strip() == rca.JOIN_AS_WORKER
    assert seen == [("alpha", SCRIPTS, SCRIPTS.parents[1] / ".env.local")]


def test_no_bound_agent_keeps_the_fail_open_proceed_and_says_why(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(reducer_self_fence, "live_holder_elsewhere",
                        lambda *a, **k: pytest.fail("must not be asked without an agent"))
    rca.main(["1"])
    out, err = capsys.readouterr()
    assert out.strip() == rca.PROCEED and "MIND_AGENT is unset" in err


def test_a_lookup_that_raises_keeps_the_fail_open_proceed(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("status call exploded")

    monkeypatch.setattr(reducer_self_fence, "live_holder_elsewhere", boom)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rca.main(["1"])
    out, err = capsys.readouterr()
    assert out.strip() == rca.PROCEED and "the fail-open verdict stands" in err
