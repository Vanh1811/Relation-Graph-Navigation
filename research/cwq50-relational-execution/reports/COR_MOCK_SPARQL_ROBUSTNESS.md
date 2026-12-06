# CoR robustness and adapter-side SPARQL statistics

## Question

Does shared-variable feedback preserve exact answers and provenance across different overlap sizes and imperfect estimates when the complete CoR path runs through the relational SPARQL adapter? What request, payload, and local runtime overhead does adapter-side counting add?

## Offline fixture and controls

The sweep uses 12 fixed-seed synthetic graphs: six exact shared (answer, organization) overlap sizes (3, 4, 5, 6, 7, and 9), with two fixtures at each size. Every graph has 30 path candidates and four terminal constraints. Initial exact bound counts are rel.a=10, rel.b=100, rel.c=15, and rel.d=18. After rel.a, the exact remaining counts are rel.b=overlap size, rel.c=7, and rel.d=8.

All data and count requests run through `RelationalSparqlAdapter` using rendered typed `VALUES` and `COUNT` queries, with an injected deterministic local SPARQL JSON evaluator. The mock transport is capped at 12 requests per run. Batched statistics are opt-in and bounded to 16 union branches, 1,024 total input rows, 262,144 query bytes, and one physical COUNT request per feedback batch. The offline model client is forbidden; no external model, Freebase, endpoint, or SPARQL request is made.

The five policies are:

1. **No feedback:** five data queries and no count queries; input-order tie outcome is rel.a → rel.c → rel.b → rel.d.
2. **Per-candidate exact feedback:** four initial COUNT requests plus three after the first join; 12 total requests.
3. **Batched exact feedback:** the same seven candidate counts in two physical COUNT requests (one initial and one post-join batch); seven total requests.
4. **Neutral feedback:** four initial COUNT requests, then a local neutral estimate of seven rows for each remaining candidate; nine total requests.
5. **Incorrect rel.d estimate:** exact initial and post-join counts, but the post-join rel.d estimate is replaced with 1 although its COUNT result is 8; 12 total requests. Other candidates retain exact post-join estimates.

After rel.a, rel.b and rel.c use the shared signature (answer, organization), while rel.d uses only answer. Each final binding retains its five source queries and five source rows.

## Results

The table reports means over the 12 fixtures per policy. Data rows exclude COUNT result rows. Total query bytes include both data and COUNT requests. The batched query returns the same seven exact candidate estimates as the per-candidate control.

| Policy | Mean data rows | COUNT requests | Total mock requests | Mean mock triple visits | Mean COUNT bytes | Mean total query bytes | Median local end-to-end time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No feedback | 55.17 | 0 | 5 | 865 | 0 | 2,891.75 | 25.13 ms |
| Per-candidate exact | 53.50 | 7 | 12 | 2,076 | 6,228 | 9,064.75 | 31.12 ms |
| Batched exact | 53.50 | 2 | 7 | 2,076 | 6,043 | 8,879.75 | 30.90 ms |
| Neutral feedback | 55.17 | 4 | 9 | 1,557 | 4,197 | 7,088.75 | 30.56 ms |
| Incorrect rel.d=1, actual COUNT=8 | 56.92 | 7 | 12 | 2,076 | 6,228 | 9,106.50 | 31.52 ms |

Every policy used five data queries per run. Across all 12 fixture groups, typed answer/organization bindings and complete provenance were identical. All 60 CoR traces validated, and request-attempt hashes and usage-accounting totals matched every dispatched mock query.

Both exact policies reduced data rows by 1.67 per run (3.0%) relative to no feedback. Batching cut COUNT requests from seven to two (−71.4%) and total requests from 12 to seven. It lowered mean COUNT bytes from 6,228 to 6,043 (−3.0%) and total query bytes from 9,064.75 to 8,879.75 (−2.0%). Local mock triple visits were unchanged at 2,076 per run because the evaluator scans each candidate branch; the batched query did not reduce that local work. Its isolated median local runtime was 30.90 ms versus 31.12 ms for per-candidate exact counts and 25.13 ms for baseline. The 0.22 ms difference between exact modes is too small for a speed claim; both were slower than baseline in this run. The deliberately low rel.d estimate raised mean data rows to 56.92 (+3.2%). Neutral feedback retained baseline data rows while using four COUNT requests and 1,557 mock triple visits per run. The timing sample was collected without the full test suite running concurrently; timing remains local and descriptive.

These timings are descriptive measurements from one 60-run sweep on the local mock and are sensitive to runtime noise. Mock triple visits count local evaluator work for data and COUNT branches; they are not a proxy for remote store work. The request counts, returned rows, and rendered query bytes are deterministic for this fixture design.

## Interpretation

This is end-to-end evidence that the relational executor can obtain path-conditioned counts through the adapter's own SPARQL renderer and response parser, use different shared-variable signatures for different candidates, and preserve exact answers, lineage, and request traces. A bounded tagged-UNION query returns the same candidate counts in two requests rather than seven. Incomplete or malformed count responses fail closed before terminal data queries. Branch count, total input rows, query bytes, and physical requests have explicit limits.

The results support keeping feedback opt-in. Batching substantially reduces COUNT round trips and modestly lowers query bytes, but the exact plan still saves only 3.0% of data rows and total query bytes remain about 3.1 times baseline. Mock evaluator work is unchanged and local runtime does not improve reliably. Wrong cardinalities can increase execution work.

This does not establish CWQ accuracy, benchmark improvement, Freebase query plans, remote scanned rows, endpoint latency, billing, or remote completeness. The mock evaluator scans local triples for each request; that visit count is not a proxy for remote store work. The adapter requires a complete typed xsd:integer count response and does not guarantee a stable remote graph snapshot across multiple requests.

## Reproduction

From the research phase directory, run a fresh summary generation:

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_robustness_sweep --output /private/tmp/cor-mock-sparql-robustness.json

The output command refuses to overwrite an existing file. No model, endpoint, Freebase, or live SPARQL request is made.
