# CoR terminal conjunction pushdown through mocked SPARQL

## Question

Can the typed relational executor send several terminal constraints as one bounded SPARQL basic graph pattern while preserving typed CoR answers and the provenance source for every atom? Does the fused query change end-to-end request, response, and local execution work under a request cap?

## Design

The experiment runs the actual offline `CoRAgent.answer` loop through `RelationalSparqlAdapter`. Its injected transport evaluates rendered SPARQL JSON locally over fixed synthetic triples. The adapter's normal renderer, typed `VALUES`, response parser, completeness gates, executor, and trace projection remain in the path. No live model, Freebase, endpoint, or SPARQL request is made.

Twelve fixed-seed fixtures vary exact shared `(answer, organization)` overlap sizes 3, 4, 5, 6, 7, and 9, with two seeds per size. Each fixture has 30 CoR path candidates and four terminal atoms. Three atoms bind `(answer, organization)`; the fourth binds only `answer` and a fixed URI. The fused SPARQL query therefore exercises heterogeneous variable projections inside one conjunction. Four conditions run per fixture: per-atom and fused execution, each at a five-request reference cap and a two-request cap, for 48 total runs.

The path query consumes one request. At cap five, per-atom execution can send four more terminal requests; conjunction pushdown sends those four atoms in one request. At cap two, the path and first per-atom query leave the control incomplete, while one fused BGP can complete within the same cap. The adapter enforces limits of 16 conjunction atoms, 1,024 input binding rows, and 262,144 query bytes.

## Results

| Measure across 12 complete cap-five runs | Per-atom control | Fused conjunction |
| --- | ---: | ---: |
| Mean dispatched requests | 5 | 2 |
| Mean returned data rows | 55.17 | 34.08 |
| Mean rendered query bytes | 2,891.75 | 1,348 |
| Mean mock triple visits | 865 | 865 |
| Median local end-to-end time | 25.08 ms | 17.40 ms |

The fused path uses 60% fewer dispatched requests, returns 38.2% fewer mock data rows, and sends 53.4% fewer query bytes for these fixtures. The local evaluator performs the same 865 full graph-scan visits per run for both paths; that counter excludes VALUES-row matching. Its median time is lower for the fused path in this run, but the timing covers Python fixture and mock execution and cannot predict a remote endpoint's planning, scan, or network cost.

At a two-request cap, all 12 fused runs complete and match their cap-five typed answer bindings. All 12 per-atom controls stop incomplete and emit no answers. This is a bounded execution-completeness result: a single conjunctive request lets the same CoR path finish where the separate-request schedule cannot.

At the five-request cap, all fixtures preserve the same typed `(answer, organization)` rows and answer IDs under both execution strategies. The provenance audit now distinguishes observed query-result rows from inferred triple identities. Per-atom execution retains five observed query-row IDs per final binding: one path result and four terminal atom results. Fused execution retains two: one path result and one joined BGP solution mapping. Its trace separately records four logical RDF triple identities reconstructed from the typed mapping and links them to the observed BGP row; `physical_triple_observed` is explicitly false because the endpoint returned no per-triple row IDs. The reconstructed logical identities match the per-atom control. All 48 execution traces passed the strengthened trace contract and reconciled request attempts against the mock transport.

## Decision and limits

Keep conjunction pushdown **opt-in**. The evidence supports a material architectural change in how CoR terminal constraints are dispatched, with fewer request round trips and a demonstrable fixed-budget completion case. It does not show an answer-accuracy gain: both strategies implement the same conjunction, and complete runs preserve answers. The row and byte reductions describe mock responses and query strings. Identical mock triple visits and local-only timing show why these metrics must not be presented as reduced remote scans or production speedup.

The SPARQL evaluator is local and deterministic; it cannot establish endpoint dialect acceptance, optimizer behavior, graph-snapshot consistency, completeness, remote latency, billing, or failure rates. Duplicate SPARQL solution mappings are deduplicated according to `SELECT DISTINCT` semantics while raw transport response counts remain in dispatch evidence. Empty complete results remain distinct from missing or failed responses; row-cap truncation suppresses partial answers; typed literals preserve lexical form and datatype; reverse atoms retain physical subject/object order. The overlap values are controlled fixture parameters, not a model of real Freebase correlations. This is not a CWQ-50 or Fresh50 result.

The current frozen-CWQ protocol distinguishes complete-answer quality from execution behavior and names per-atom versus fused execution as a paired architecture comparison. The recorded CWQ cohort remains unchanged. The manifest was recovered from the approved earlier research worktree and its exact bytes match the recorded hash, but the gold-free input projection and eligible saved CoR/TGAR predictions remain absent; no score can be computed. The protocol remains a draft and does not authorize a live run.

## Reproduction and review

From this phase directory, use fresh paths (the driver refuses to overwrite existing files):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_conjunction_pushdown \
  --output /private/tmp/cor-conjunction/summary.json \
  --trace-output /private/tmp/cor-conjunction/traces.json
```

Open [`../web/cor-terminal-conjunction-pushdown.html`](../web/cor-terminal-conjunction-pushdown.html) to compare the request and execution measurements and verify the representative full CoR traces against the summary's SHA-256 digest. The experiment includes four representative traces (both budgets and both strategies); the tests validate every trace from all 48 runs.
