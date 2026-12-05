# Typed Hash Join and Trace Evidence Ablation

## Status

- Branch: `research/cwq50-relational-execution-2026-12-02`
- Base commit: `62a79e0`
- State: local and uncommitted; nothing staged, committed, or pushed.
- Scope: deterministic synthetic fixtures only. No CWQ/Fresh50 rows, gold answers, models, or live graph services were used.

## Hypothesis

For conjunctions with shared variables, an index keyed by the full typed identity of every shared binding can preserve the nested-loop result order and provenance while avoiding checks across different key groups. A complete trace can account for rejected pairs through exact key partitions without storing one event record per rejected pair.

## Design

The executor builds an ordered right-side index using each shared variable's `(kind, value, datatype, language)` identity. It then probes the index once per left row and emits matching bucket pairs in their original right-side order. Conjunctions with no shared variables still use a cartesian product.

AND merge events carry `relational-join-evidence.v1` with candidate, bucket, match, and elimination counts; ordered typed key partitions; unmatched input row IDs; and every matched left/right/output row ID triple. The legacy `eliminations` list remains present but empty for these merges, and `pairwise_elimination_records: false` makes that explicit. The trace recorder checks the evidence against retained inputs and outputs, including typed keys, partition coverage, row ordering, output bindings, and query/row/branch lineage.

## Controlled synthetic results

The review demo includes a 128-row left input and 128-row right input with disjoint URI keys. An independent nested-loop reference iterates all 16,384 candidate pairs. The indexed executor makes 128 left-key probes, visits 0 same-key bucket pairs, emits 0 output pairs, and accounts for all 16,384 rejected candidates in 256 exact partitions. The reference and indexed output pair sequences are identical.

A duplicate-key fixture separately checks multiplicity and ordering: 9 possible pairs yield 5 outputs, kept in left-input then right-bucket order. This confirms that repeated keys preserve relational multiplicity and lineage.

These counts describe this fixture's work structure. They do not establish wall-clock speed, behavior under adversarial hash collisions, production query cost, or answer-quality changes.

## Checks

- `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **31 passed**.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7 passed**.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **6 passed**.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13 passed**.
- `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4 passed**.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, generated the deterministic demo data.
- `node --check web/relational-demo.mjs` — **passed**.
- `node --test web/relational_demo_smoke_test.mjs` — **5 passed**.
- `git diff --check` — **passed**.
- Full phase discovery ran **62 tests** and had one import error: `tests/test_i41_runtime.py` cannot import the absent `chain_of_relations` package from `snapshots/iter41_checkpoint_a/source`.
- The separate historical `offline-replay/tests` run executed **12 tests with 2 failures**. Both depend on the absent `offline-replay/data/strategy_spec.json`; this artifact directory is not present in the checkout. The replay artifacts were not recreated or changed.

## Remaining evidence and next work

The synthetic fixtures establish semantic and trace parity for the tested cases only. The local browser page was not rendered in this environment because its HTTP server could not bind a socket; its JSON, JavaScript syntax, and Node smoke checks pass. CoR/TGAR runtime integration still needs the pinned source package and call-site parity checks. The strict versioned plan parser and canonical JSON execution round trip are now implemented; the next offline milestone is broader differential execution across generated typed graph fixtures.
