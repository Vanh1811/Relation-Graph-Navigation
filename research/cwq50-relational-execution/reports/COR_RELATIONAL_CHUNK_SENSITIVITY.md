# CoR chunked VALUES sensitivity sweep

## Question and method

Does the local returned-row benefit from typed, chunked `VALUES` depend on both path candidate count and unrelated matches on terminal predicates? The sweep runs the repository's real `CoRAgent.answer` loop with the injected synthetic SPARQL JSON transport. It compares unbound and pushed terminal constraints under the same five-attempt budget at 128, 256, 257, 384, and 512 path candidates. Each candidate count is combined with 0, 128, or 512 decoy rows on each of the two terminal predicates.

Candidate nationality/profession membership scales deterministically from the 257-candidate stress fixture. The same synthetic answer IDs and duplicate path-edge behavior are used at a given candidate count across decoy settings. The adapter allows 256 input rows per VALUES query and at most two chunks. Every run validates both CoR execution traces, compares answer IDs and answer-row multiplicity, checks path-lineage shape, and completes within the shared request cap. The fixture and test explicitly reject network connections.

## Results

Rows below are terminal JSON rows returned by the local fixture transport. Calls are physical mock transport dispatches for the full CoR path plus both terminal constraints.

| Path candidates | Decoys per predicate | Unbound rows | Chunked rows | Fewer rows | Calls unbound → chunked | Answers |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 0 | 164 | 164 | 0.00% | 3 → 3 | 64 |
| 128 | 128 | 420 | 164 | 60.95% | 3 → 3 | 64 |
| 128 | 512 | 1,188 | 164 | 86.20% | 3 → 3 | 64 |
| 256 | 0 | 328 | 328 | 0.00% | 3 → 3 | 128 |
| 256 | 128 | 584 | 328 | 43.84% | 3 → 3 | 128 |
| 256 | 512 | 1,352 | 328 | 75.74% | 3 → 3 | 128 |
| 257 | 0 | 328 | 328 | 0.00% | 3 → 4 | 128 |
| 257 | 128 | 584 | 328 | 43.84% | 3 → 4 | 128 |
| 257 | 512 | 1,352 | 328 | 75.74% | 3 → 4 | 128 |
| 384 | 0 | 491 | 491 | 0.00% | 3 → 5 | 192 |
| 384 | 128 | 747 | 491 | 34.27% | 3 → 5 | 192 |
| 384 | 512 | 1,515 | 491 | 67.59% | 3 → 5 | 192 |
| 512 | 0 | 655 | 655 | 0.00% | 3 → 5 | 256 |
| 512 | 128 | 911 | 655 | 28.10% | 3 → 5 | 256 |
| 512 | 512 | 1,679 | 655 | 60.99% | 3 → 5 | 256 |

All 15 parameter pairs sent all path candidates to CoR reasoning and returned identical answer-ID digests, answer-row counts and multiplicities, and lineage-shape digests between the two strategies. No direct-generation fallback ran. All 60 path and constraint execution traces across the 30 strategy runs validated; every request was reserved and dispatched, and every run completed within the cap. The exact result grid is `web/cor-chunk-sensitivity.v1.json`; its browser page validates the scope, grid, budget, answer, lineage, and trace summaries before rendering.

The fixture shows two distinct regimes. At or below 256 candidates, both plans use three calls, and the local row reduction is exactly the decoys excluded by binding. Above the input boundary, chunking adds one call at 257 candidates and two at 384/512. With zero decoys those calls reduce no terminal rows. At 257, the first constraint filters the 257 bindings down to 200, so the second constraint fits one query; at 384 and 512 both terminal stages still require two chunks. With 512 decoys per predicate, chunking reduces local returned rows by 60.99–86.20% but incurs those extra calls above the boundary.

The JSON transport still scans the in-process fixture. These results do not measure endpoint-side graph scans, remote transfer, latency, billing, answer accuracy, or CWQ/Fresh50 benchmark performance. The deterministic CoR reasoner and graph are synthetic; no cohort, gold labels, holdouts, model API, or live SPARQL endpoint was used.

## Reproduction and checks

From `research/cwq50-relational-execution`, choose a new output path because the generator refuses to overwrite:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_sensitivity \
  --output /private/tmp/cor-chunk-sensitivity.v1.json
```

`cmp` against `web/cor-chunk-sensitivity.v1.json` should succeed. The focused Python test covers all 15 pairs; the browser smoke test validates the matrix and rejects a changed answer digest or external-request record. The combined executor/CoR regression and site smoke results are recorded in `RESEARCH_PROGRESS.md`.
