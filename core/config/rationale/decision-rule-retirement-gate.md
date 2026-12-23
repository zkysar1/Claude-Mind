# Rationale: Decision Rule Retirement Liveness Gate

Referenced from `core/config/reflect-maintain-modes/curate-memory.md` (reflect-maintain's Memory mode) Step 2.55 and `core/scripts/decision-rules-coverage.py`. Why the retire lane opens only when the `applied` counter is measured to be live.

## Why an absent stamp is not evidence of disuse

Step 2.55 retires a Decision Rule whose `applied` counter reads 0 and whose age passes 60 days. The counter has one writer: agent self-report (aspirations-execute Phase 4.04, through `decision-rules-increment.sh`). A rule that informed an execution and was never reported looks exactly like a rule that was never used, so on a sparse counter `applied == 0` is the default state of every rule and says nothing about use. Phase 4.04 itself calls an empty self-report legitimate (many goals run without citing a rule), and the writer counts a rule only when the quoted text matches it at 70 percent token overlap, so the counter measures citation, not use. The age test does not repair that: age is a clock, and a clock-only staleness heuristic needs an evidence gate before it deletes (guard-138).

The gate therefore measures whether the evidence exists at all, and treats "measured nothing" as blocking (guard-2560). Unknown must not render as empty when the consumer deletes on the answer, and a predicate that matches nearly everything is the shape to refuse, not to run (rb-6174). Any failure of the census, from a missing tree to a renamed helper in the retire script, reads as SKIP.

## Why four conditions

GO needs all of them, because each answers a different way the counter can be unfit:

- **Coverage at or above the floor.** The unstamped share is the lane's candidate set, so the floor is a ceiling on its blast radius.
- **Counter age at or above the retirement window.** A rule old enough to retire must have had a full window under a live counter. The earliest stamp date is only a proxy for when the counter started: it can be later than the real start (that errs toward SKIP) or earlier than steady operation, as when a test run stamps a few rules and the writer then goes quiet. The coverage floor and the freshness condition are what guard that second direction.
- **Freshness.** The latest stamp is at most 7 days old. Stamps persist, so a writer that stopped after reaching the floor would keep the coverage figure high while every newer rule read as unused. A freshness gate on a retirement signal is what guard-841 asks for.
- **Readable.** An unreadable node file drops out of numerator and denominator alike, so the census cannot speak for it. Any such file blocks the gate.

Rules are counted with `decision-rule-retire.py`'s own grammar (`_spans`), so the census measures exactly what the lane could delete, including its handling of code fences and of a node that carries the section more than once. The stamp pattern is strict, the same form the writer appends, and a test round-trips the writer's output through it.

## Why the floor is 25 percent

The earlier prose gate stated a 5 percent floor and sat after the retire command it was meant to precede. At 5 percent, 95 percent of rules still read as `applied == 0` by default, so a gate that opened there would retire nearly the whole tree on an instrument that had barely started. At 25 percent at most three rules in four can be candidates, and the stamped quarter shows the counter records use at scale.

The number is a judgment, not a derivation: no measured reporting rate for the writer exists to derive it from. At the pace measured below (66 stamped rules in 62 days, about one a day) 25 percent is years away, so in practice the lane stays dormant until adoption of the counter changes. The floor, not a calendar date, decides when it opens, and `--floor` lowers it in one flag once a reporting rate has been measured directly.

## What was measured

| When | Source | Nodes with the section | Rules | Stamped | Notes |
|---|---|---|---|---|---|
| 2026-09-16 to 09-29 | the goal's own census (two agents) | 603 to 654 | 3,738 to 4,165 | about 0.2% | counter just introduced |
| 2026-10-02 | g-001-01 | n/a | 2,960 | 6 (0.20%) | 1 node, one date; `applied == 0` matched 1,199 lines in 309 nodes by default |
| 2026-11-24 | g-115-10119, this gate's first run | 983 | 5,575 | 66 (1.18%), all at 1 or more | stamps dated 2026-09-23 to 2026-11-20; 0 retired-rule archives exist, so the lane has not run through `decision-rule-retire.sh` |

## What the gate does not do

It does not make the counter live: more rules get stamped only when Phase 4.04's self-report runs and its matcher lands. The matcher is not what holds coverage down: a verbatim quote of a rule without its source tail clears the 0.70 overlap for 99.0 percent of the `- IF ` lines (53 of 5,201 fall below, measured 2026-11-24), so citation volume is the limiter. Nor can the counter reach every rule the lane counts: `decision-rules-increment.py` stamps only a line that starts with `- IF `, while `decision-rule-retire.py` starts a rule at any `- ` line, so 380 of 5,577 rules (6.8 percent, in 89 nodes: 270 bold-wrapped, 110 other forms) can never carry a stamp and would read as unused by construction once the gate opens. That is a latent mismatch in the lane, not in the gate, and it was filed as its own follow-up, g-115-15793 (origin signal `idea:g-115-10119-unstampable-rules`). It sets no per-pass cap on retirements, because a cap bounds the blast radius and not correctness, and `decision-rule-retire.sh` archives every rule it removes (guard-7756). Neither belongs to this gate.

## Cross-references

- g-115-10119 — the goal that filed this gate; g-001-01 — the 2026-10-02 measurement and the prose gate it replaced
- guard-2560 — a gate that authorises a destructive step treats "measured nothing" as blocking
- guard-138 — a clock-only staleness heuristic needs an evidence gate before it deletes
- guard-841 — a counter used as a retirement signal must be value-density or freshness-gated
- rb-6174 — arming a destructive lane: refuse the match-everything predicate, fail closed
- guard-7756 — a retired rule stays recoverable (`decision-rule-retire.sh`)
- `core/config/reflect-maintain-modes/curate-memory.md` Step 2.55 — the consumer of this gate
- `core/scripts/decision-rules-coverage.py` — the census and verdict; `decision-rules-increment.py` — the counter's only writer
