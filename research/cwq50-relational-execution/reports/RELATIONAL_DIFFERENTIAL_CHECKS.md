# Generated Relational Differential Checks

## Purpose

Check whether both the authored conjunction and the planner-reordered conjunction preserve typed binding results under generated graph shapes. An independent test oracle scans each relation atom, then enumerates compatible row combinations with a nested-loop natural join. The oracle does not call `RelationalExecutor` or the join planner.

## Fixture design

The fixed seeds are `1700–1703`, `1800–1803`, `1900–1903`, and `2000–2003`, covering 16 cases across four shapes:

- Star conjunctions with URI and literal leaves, variable fan-out, and a constant anchor in selected seeds.
- Chain conjunctions with both forward and reverse relation directions.
- Triangle conjunctions with cycles and mixed relation directions.
- Literal-key bridges where lexical matches can differ by datatype or language tag.

Selected fixtures repeat a triple to check that the in-memory graph applies its declared set semantics. All graph data and plan terms are synthetic; no cohort, answer label, model, or external graph is read.

## Evidence checked

For each case, the test compares original and cardinality/distinct-count planned execution to the oracle as a multiset of full typed bindings. It also compares the emitted URI-answer set, checks the complete result state and query lineage, then projects both executions through `cwq50.trace.v1` and validates their query, merge, and terminal events. The 16 cases therefore validate 32 full execution traces.

This is semantic differential coverage for the included fixtures. It does not establish planner quality, performance, Freebase behavior, or answer accuracy on CWQ/Fresh50.

## Reproduction

From the phase directory:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_differential.py' -v
```
