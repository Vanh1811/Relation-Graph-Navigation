# Statistics-guided CoR constraint ordering

## Question and controlled change

Can the existing relational planner use adapter statistics to reorder terminal constraints in the real CoR answer loop, reducing local returned rows and physical chunk calls without changing the answer or provenance contract?

The source constraint order is `rel.nationality` then `rel.profession`. The ablation compares (1) unbound terminal execution, (2) chunked VALUES in source order without statistics, and (3) chunked VALUES with statistics supplied by a fixture-only adapter. That adapter delegates `statistics_for` to an `InMemoryGraphAdapter` over the exact same synthetic triples, including the decoys. The planner therefore receives exact relation counts, distinct counts and typed frequencies without making another query. Every run uses the same five-attempt budget and real `CoRAgent.answer` path over the local SPARQL JSON transport.

The fixture estimates correctly prefer profession first. For 512 candidates and 512 decoys, the full fixture has 768 `rel.profession` matches and 911 `rel.nationality` matches. The planner changes terminal order to profession then nationality. The stats provider is intentionally idealized and unavailable from the current live `RelationalSparqlAdapter`; the test demonstrates the planner's effect when reliable statistics exist.

## Results

Rows are local terminal JSON rows; each call count includes CoR path execution. All runs complete within the same cap of five.

| Candidates | Decoys per predicate | Unbound rows / calls | Source-order chunked rows / calls | Statistics-order rows / calls | Rows saved vs source order | Calls saved | Answers |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 0 | 164 / 3 | 164 / 3 | 128 / 3 | 36 | 0 | 64 |
| 128 | 512 | 1,188 / 3 | 164 / 3 | 128 / 3 | 36 | 0 | 64 |
| 256 | 0 | 328 / 3 | 328 / 3 | 256 / 3 | 72 | 0 | 128 |
| 256 | 512 | 1,352 / 3 | 328 / 3 | 256 / 3 | 72 | 0 | 128 |
| 257 | 0 | 328 / 3 | 328 / 4 | 256 / 4 | 72 | 0 | 128 |
| 257 | 512 | 1,352 / 3 | 328 / 4 | 256 / 4 | 72 | 0 | 128 |
| 384 | 0 | 491 / 3 | 491 / 5 | 384 / 4 | 107 | 1 | 192 |
| 384 | 512 | 1,515 / 3 | 491 / 5 | 384 / 4 | 107 | 1 | 192 |
| 512 | 0 | 655 / 3 | 655 / 5 | 512 / 4 | 143 | 1 | 256 |
| 512 | 512 | 1,679 / 3 | 655 / 5 | 512 / 4 | 143 | 1 | 256 |

All ten settings preserve the same answer IDs, answer-row multiplicity, and source path-lineage shape across all three strategies. All 60 path/constraint traces validate. Every matrix setting sends every path candidate to reasoning, returns a complete result, and makes no direct-generation fallback.

At 384 and 512 candidates, selective ordering cuts the planner's second predicate input below 256 after the first constraint returns, reducing the total from five calls to four. At 257, the initial 257 candidate values still require two chunks, so reordering saves rows but not a call. At or below 256, both chunked predicates fit one request each. With zero decoys, the improvement over source-order chunking comes solely from filtering the less selective predicate's candidates earlier. With 512 decoys, binding pushdown already removes unrelated rows; statistics ordering further reduces the remaining candidate-related rows.

### Four-call fail-closed control

At 512 candidates and 512 decoys per predicate, both plans receive a four-call cap. Source-order chunking dispatches the path query, two nationality chunks, and one profession chunk. Its next chunk is denied before transport; CoR returns `INCOMPLETE_EXECUTION`, emits no answer, and makes no direct-generation fallback. Statistics order dispatches the path query, two profession chunks, then one nationality chunk. It completes in four calls and returns the same **256 answer IDs** as the five-call reference. The denied request makes no reservation, and both control traces validate. This establishes a budget-sensitive completion difference on this fixed fixture; it does not imply that production statistics will choose the same order.

The stats provider has full synthetic-graph knowledge. This result is conditional on accurate adapter statistics and is not evidence that a live endpoint exposes equivalent counts or frequencies. No endpoint scans, transfer, latency, billing, benchmark accuracy, or frozen-cohort results were measured. No CWQ/Fresh50/gold/holdout input or external service was used.

## Frozen-cohort evidence status

The local `offline-replay/` inventory is the historical mixed Fresh50 replay, not the frozen CWQ-only cohort, and remains separate. The untracked baseline audit reports zero eligible saved CoR/TGAR predictions and traces for the 50 frozen IDs. In this checkout, the documented `data/cohort_manifest.csv`, `data/inference_inputs.jsonl`, and `data/cohort_freeze_receipt.json` are absent; a filename-only search found no copies in the worktree. No sealed material was opened. The frozen-CWQ accuracy comparison therefore remains unavailable here.

## Reproduction and checks

From `research/cwq50-relational-execution`, choose two new output paths because the generator refuses to overwrite:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_planner_ablation \
  --output /private/tmp/cor-planner-order.v1.json \
  --trace-output /private/tmp/cor-planner-order-traces.v1.json
```

The generated summary is 50,814 bytes. The complete 512-candidate, four-call planner trace is 4,034,027 bytes and is loaded by the page only after the reviewer requests it. The exact Python and browser test commands and outcomes are recorded in `RESEARCH_PROGRESS.md`.
