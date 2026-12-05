# Repeated-Predicate Atom-Hint Ablation

## Hypothesis

Relation-ID-keyed cardinality and distinct-count maps cannot distinguish two atoms that scan the same predicate with different directions or typed constants. A stable fingerprint of the full atom should allow exact per-atom estimates while retaining relation-level hints as a compatibility fallback.

## Fixture

One synthetic plan contains two atoms with relation ID `rel.edge`:

1. A forward variable scan, `?person rel.edge ?role`, which returns 9 rows.
2. A reverse atom with left variable `person`, relation `rel.edge`, and right constant `m.anchor`; it matches graph triples `(m.anchor, rel.edge, ?person)` and returns 1 row.

The 9-row broad result includes the anchor triple as an additional forward match. Both atoms share `person`. No external graph or model is used.

## Result

Relation-ID-only hints can store one value for `rel.edge`; with the broad count of 9 they rank both atoms equally and preserve the source order. `relation_atom_key` fingerprints relation, direction, variables, and typed constants. Atom-specific hints preserve the counts 9 and 1 and put the reverse constant filter first.

| Evidence | Relation-ID hint | Atom-specific hints |
| --- | ---: | ---: |
| Atom order | Broad scan, then constant filter | Constant filter, then broad scan |
| Query rows returned in order | 9, 1 | 1, 9 |
| Left-side hash-key probes | 9 | 1 |
| Adapter calls | 2 | 2 |
| Typed output rows / emitted IDs | Same | Same |

The probe count describes join-index lookup order in this fixture. The total input rows are 10 in either order, and the right-side index contains the opposite input. This comparison makes no wall-clock, backend-scan, request-count, or latency claim.

## Reproduction

From the phase directory:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_demo.py' -v
```
