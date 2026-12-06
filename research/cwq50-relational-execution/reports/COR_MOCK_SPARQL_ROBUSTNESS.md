# CoR robustness and adapter-side SPARQL statistics

## Question

Does shared-variable feedback preserve exact answers and provenance across different overlap sizes and imperfect estimates when the complete CoR path runs through the relational SPARQL adapter? What request, payload, and local runtime overhead does adapter-side counting add?

## Offline fixture and controls

The sweep uses 12 fixed-seed synthetic graphs: six exact shared (answer, organization) overlap sizes (3, 4, 5, 6, 7, and 9), with two fixtures at each size. Every graph has 30 path candidates and four terminal constraints. Initial exact bound counts are rel.a=10, rel.b=100, rel.c=15, and rel.d=18. After rel.a, the exact remaining counts are rel.b=overlap size, rel.c=7, and rel.d=8.

All data and exact count requests run through the production RelationalSparqlAdapter using its rendered typed VALUES and COUNT queries, with an injected deterministic local SPARQL JSON evaluator. The complete mock transport is capped at 12 requests per run; each statistics batch is capped at 16 count queries. The offline model client is forbidden and no external model, Freebase, endpoint, or SPARQL requests are made.

The four policies are:

1. **No feedback:** five data queries and no count queries; input-order tie outcome is rel.a → rel.c → rel.b → rel.d.
2. **Exact feedback:** four initial COUNT queries and three post-join COUNT queries, for 12 total requests.
3. **Neutral feedback:** four initial COUNT queries, then a local neutral estimate of seven rows for each remaining candidate; nine total requests.
4. **Incorrect rel.d estimate:** exact initial and post-join counts, but the post-join rel.d estimate is replaced with 1 although its COUNT result is 8; 12 total requests. Other candidates retain their exact post-join estimates.

After rel.a, rel.b and rel.c use the shared signature (answer, organization), while rel.d uses only answer. Each final binding retains its five source queries and five source rows.

## Results

The table reports means over the 12 fixtures per policy. Data rows exclude the one-row COUNT responses so execution-result rows remain comparable. Total query bytes include both data and COUNT requests.

| Policy | Mean data rows | COUNT requests | Total mock requests | Mean mock triple visits | Mean COUNT bytes | Mean total query bytes | Median local end-to-end time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No feedback | 55.17 | 0 | 5 | 865 | 0 | 2,891.75 | 26.98 ms |
| Exact feedback | 53.50 | 7 | 12 | 2,076 | 6,228 | 9,064.75 | 33.70 ms |
| Neutral feedback | 55.17 | 4 | 9 | 1,557 | 4,197 | 7,088.75 | 31.59 ms |
| Incorrect rel.d=1, actual COUNT=8 | 56.92 | 7 | 12 | 2,076 | 6,228 | 9,106.50 | 32.75 ms |

Every policy used five data queries per run. Across all 12 fixture pairs, typed answer/organization bindings and complete provenance were identical. All 48 CoR traces validated, and the hashed request-attempt events and usage-accounting totals matched every dispatched mock query.

Exact feedback reduced data rows by 1.67 per run (3.0%) relative to the no-feedback schedule. It added seven count requests per run, raised mean total query bytes from 2,891.75 to 9,064.75 (about 3.1 times baseline), and increased mock triple visits from 865 to 2,076 per run. In this local sweep, its median end-to-end time was 6.72 ms higher. The deliberately low rel.d estimate moved rel.d second; its eight-row join increased mean data rows to 56.92, 3.2% above baseline. Neutral feedback retained baseline data rows while still using four count requests and 1,557 mock triple visits per run.

These timings are descriptive measurements from one 48-run sweep on the local mock and are sensitive to runtime noise. Mock triple visits count local evaluator work for both data and COUNT requests; they are not a proxy for remote store work. The request counts, returned rows, and rendered query bytes are deterministic for this fixture design.

## Interpretation

This is end-to-end evidence that the relational executor can obtain path-conditioned counts through the adapter's own SPARQL renderer and response parser, use different shared-variable signatures for different candidates, and preserve exact answers, lineage, and request traces. Incomplete or malformed count responses fail closed before terminal data queries. Input rows, statistics query batches, and total mock requests are bounded.

The measured tradeoff does not support enabling feedback by default: a 3.0% reduction in returned data rows costs seven extra requests and about 3.1 times the query bytes on this fixture. Wrong cardinalities can increase execution work. A batched count-query design is the next architecture experiment to determine whether round trips can be reduced without changing estimates or answer behavior.

This does not establish CWQ accuracy, benchmark improvement, Freebase query plans, remote scanned rows, endpoint latency, billing, or remote completeness. The mock evaluator scans local triples for each request; that visit count is not a proxy for remote store work. The adapter requires a complete typed xsd:integer count response and does not guarantee a stable remote graph snapshot across multiple requests.

## Reproduction

From the research phase directory, run a fresh summary generation:

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_robustness_sweep --output /private/tmp/cor-mock-sparql-robustness.json

The output command refuses to overwrite an existing file. No model, endpoint, Freebase, or live SPARQL request is made.
