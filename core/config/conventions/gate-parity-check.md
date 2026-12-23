# Gate Registry Parity Check

Recurring audit (g-115-14066). Load via `load-conventions.sh gate-parity-check`.

## Structural Invariant

Every gate id that fires in telemetry must be registered in
`core/config/gates.yaml` — in `gates:` (audited) or `pending_audit:`
(awaiting asymmetry analysis). The retirement evaluator reads only `gates:`;
unregistered ids are invisible to it.

## Command

```
bash core/scripts/gate-parity-check.sh --days 30 --output human
```

Exit 0 = parity (all fired ids covered). Exit 1 = drift: unregistered ids
are printed to stdout. Exit 2 = fatal (gates.yaml missing or unparseable).

## Action on Drift

For each unregistered id, file a MEDIUM framework-hygiene goal to either:
- Add a `gates:` row (if the gate warrants full asymmetry analysis), or
- Add a `pending_audit:` entry (if it needs the same analysis as the existing
  pending entries).

Do NOT proceed to retirement evaluation until parity is restored.

## Wiring

The parity check runs before the Gate Retirement Evaluation step in
`aspirations-evolve` (SKILL.md § "Gate Retirement Evaluation"). The evolve
skill loads this convention on demand at that point.