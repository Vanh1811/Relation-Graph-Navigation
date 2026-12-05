# Above-bound CoR chunked execution stress test

## Question

Does typed `VALUES` chunking still preserve CoR answers and path lineage when the actual answer loop has more path candidates than one adapter batch can hold, and how does it trade local returned rows for physical requests under a shared request cap?

## Fixture and method

`diagnostics/offline_cor_chunk_stress.py` builds 257 synthetic employer-path candidates, returns one identical path edge twice from the mock transport, adds two terminal predicates over the same typed answer variable, and adds 512 unrelated matching rows for each terminal predicate. The adapter produces 257 unique path rows and CoR receives all 257 candidate names before terminal filtering. The local JSON transport evaluates the adapter's rendered query. The adapter's `VALUES` bound is 256 rows per query with at most two chunks; the graph row cap is 20,000. Socket connection methods raise if called, and model, graph, and SPARQL external request counts are zero.

The complete comparison runs the unbound fallback and chunked `VALUES` under the same five-attempt `RequestBudget`. A third chunked run uses cap three to deny a terminal dispatch after earlier chunks have returned. The summary JSON is about 21 KB; the complete trace record is loaded by the web page only after the reviewer requests it.

## Results

| Scenario | Cap | Local dispatches | Terminal JSON rows returned | Answers | Outcome |
| --- | ---: | ---: | ---: | ---: | --- |
| Unbound reference | 5 | 3 | 1,352 | 128 | Complete |
| Chunked `VALUES` | 5 | 4 | 328 | 128 | Complete |
| Chunked, exhausted | 3 | 3 plus 1 denied | 200 partial rows before denial | 0 | `INCOMPLETE_EXECUTION` |

Under the same cap, chunked execution returns **75.74% fewer local terminal JSON rows** and uses **one additional physical mock call** (4 instead of 3). Both complete runs expose all 257 path candidates to CoR reasoning, return the same 128 typed URI IDs, preserve answer-row multiplicity, and retain path-row provenance on every emitted result row. Every path and terminal trace validates. The cap-three run stops before the denied call reaches transport and emits neither an answer nor a direct-generation fallback.

The row reduction measures response rows produced by this synthetic transport after applying `VALUES`. The transport still iterates its local fixture triples; no endpoint graph-scan reduction, remote transfer, latency, cost, benchmark accuracy, or CWQ improvement is established. The deterministic reasoning stub always selects the terminal `Stop` action, so the result does not evaluate model quality.

## Reproduction and checks

From `research/cwq50-relational-execution`, create an empty output directory first because the generator refuses to overwrite:

```text
mkdir -p /private/tmp/cor-chunk-stress-repro-a277
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_chunk_stress --output /private/tmp/cor-chunk-stress-repro-a277/cor-chunk-stress.v1.json --summary-output /private/tmp/cor-chunk-stress-repro-a277/cor-chunk-stress-summary.v1.json
```

The full record is `web/cor-chunk-stress.v1.json`; the compact site payload is `web/cor-chunk-stress-summary.v1.json`. Both include no cohort, labels, holdouts, or external request data.

The focused test `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_cor_chunk_stress -q` passes **4/4**. The browser check `node --check web/cor-chunk-stress.mjs && node --test web/cor_chunk_stress_smoke_test.mjs` passes **6/6**. The full combined executor/CoR regression command recorded in `RESEARCH_PROGRESS.md` passes **141/141** Python tests; the combined browser suite passes **35/35**. Both generated records reproduce their checked-in versions byte-for-byte, and `git diff --check` passes.

## Next authorized work

Measure sensitivity to candidate count and decoy selectivity under a fixed dispatch cap. Identify when the extra chunk call is worthwhile based on local returned rows and answer/provenance parity; do not treat that break-even curve as a remote cost model. Keep all runs synthetic and leave the frozen cohort unchanged.
