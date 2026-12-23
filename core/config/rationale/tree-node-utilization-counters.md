# Tree-node utilization counters: what writes them, what reads them (g-378-18333)

Why `times_noise` is non-zero on almost every tree node while `times_helpful` is non-zero on a minority. Read this before reading the skew as a defect, and before gating a consumer on it.

## Writer (one)

`core/scripts/utilization-feedback.py` `update_tree_nodes` is the only writer of tree-node `times_helpful`, `times_inferred_helpful` and `times_noise`. It also recomputes `utility_ratio` for each node it touches, as `(times_helpful + 0.5 * times_inferred_helpful) / max(retrieval_count, 1)` (`_recompute_utility_ratio` in `core/scripts/tree.py`).

In the manual mode (`--helpful "k1,k2"`) the script sets `tree_noise = [k for k in tree_nodes if k not in helpful_ids]`. The flag is a WHOLE-SESSION verdict (guard-2079): every node the goal retrieved and the caller did not name helpful is marked noise. `--all-noise` marks every retrieved node, `--infer` marks the nodes inference scored as noise, and `--all-unknown` changes no counter. So noise is the complement of the helpful list, not an independent negative measurement, and it saturates by construction on any node that is retrieved often.

## Readers and what each decides

| Reader | Decides | Uses `times_noise` |
|---|---|---|
| `retrieve.py` `_utility_weight` | ranking weight of a retrieved node | only as a switch: a node with no helpful, no inferred-helpful and no noise count is exempt (weight 1.0); any noise count removes the exemption. The weight itself is `1 + (utility_ratio - center)`, clamped |
| `bulk-retire-tree-leaves.py` `_is_noisy_candidate` | the retirement slate (`--kind noisy`) | no: it reads `utility_ratio` and `retrieval_count` only; the report copies the counter through |
| `tree.py` stats | a report | aggregates it for display |

`times_noise` is not a term of `utility_ratio`, so no ranking or retirement formula subtracts it. Its effect is indirect: it removes the no-feedback exemption, after which the low `utility_ratio` of a node with no helpful credit applies.

## Measured (parsed read of the tree index, 2026-12-22)

A key-line count over the file counts keys that exist with value 0. A parsed read with a field-presence control reads, over 3280 nodes (2650 leaves): `times_noise` above 0 on 3227 nodes (2599 leaves); `times_helpful` above 0 on 756 nodes (472 leaves); `times_inferred_helpful` above 0 on every node that carries the key (2405 of 2405; 1816 of 1816 leaves); a field that cannot exist reads 0 present, 0 non-zero. Leaves with noise above 0 and no helpful or inferred-helpful credit: 750. Leaves with `utility_ratio` 0: 805.

The stored `utility_ratio` equals the formula above on 1604 of 2625 retrieved leaves. Of the 1021 that differ, 1010 are stored higher than the formula gives now. Observed: `retrieval_count` has moved since the last feedback write. Plausible mechanism (inferred, not verified): retrieval bumps `retrieval_count` without recomputing the ratio, so the ratio is refreshed only when feedback touches the node.

## Decision

A consumer does decide on these counters, but the skew is not a feeding defect: noise is the verdict complement and carries no ranking weight of its own. The framework's own diagnosis (tree node `agent-feedback-signal-asymmetry-reward-layer`) is that the signal is dense in correction and nearly empty of positive credit, and its remedy is to add positive credit, not to remove the corrective signal. Gating a consumer to ignore noise would remove the one switch that ends the no-feedback exemption. Nothing was changed in code.

When the positive side is the target, the lever is the list given to `--helpful` at Phase 4.26: name every tree node that informed the work in that one call (guard-2079).
