# Four-constraint CoR feedback study

## Question

Does iterative bound-statistics planning continue to choose useful orders when a four-constraint CoR answer needs more than one adaptive decision? How much local estimator work and request budget does it add, and what happens when one feedback estimate is wrong?

## Fixture

The driver runs the offline CoR agent through its actual answer loop with 512 synthetic path candidates and four typed terminal constraints: profession, nationality, region, and department. There are 2,560 unique triples. Every complete run has a shared six-dispatch cap: one path request, two VALUES chunks for the first 512-row constraint, and one request for each remaining constraint. A five-dispatch control tests pre-dispatch denial.

The source constraint order is profession → nationality → region → department. Path-wide match counts are profession 100, nationality 60, region 70, and department 50, so path-conditioned planning starts with department. Each profile changes only the membership overlaps within those 50 department candidates. No benchmark rows or labels construct the fixture.

## Results

| Profile | Matches inside department: profession / nationality / region | Static rows | Path-conditioned rows | Iterative rows | Change vs path | Iterative order |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Gain | 20 / 40 / 30 | 122 | 112 | 72 | −40 (−35.71%) | department → profession → region → nationality |
| Neutral | 35 / 10 / 20 | 214 | 64 | 64 | 0 | department → nationality → region → profession |
| Tie | 15 / 15 / 15 | 235 | 95 | 95 | 0 | department → profession → nationality → region |

Each profile's static, path-conditioned, and iterative runs preserve answer IDs, answer multiplicity, and lineage-shape digests. Complete runs use six transport calls. The tie case changes order but saves no rows.

In the gain profile, feedback sees 20 profession, 30 region, and 40 nationality matches after department, and selects profession. From the 20 profession matches, it sees one region and 20 nationality matches and selects region. The final nationality constraint is the only remaining choice and is not estimated. Its trace carries a null estimate only for that singleton step.

## Estimator work and controls

Path-conditioned execution uses two full local graph passes over the complete CoR run: one path-relation estimate and one initial batch over all four constraints. Iterative feedback uses four passes: it reuses those initial estimates and adds two batches over the three and two remaining alternatives. The increment is **5,120 triple visits** and **12,800 candidate-atom checks** on this 2,560-triple graph. It does not add a transport call.

The deliberately biased control leaves the first replan exact, then reports one nationality match and 30 region matches when the actual counts are 20 and one. It chooses nationality next and returns **91 rows**, 19 more than exact feedback's 72. Answer and lineage digests stay the same.

At cap five, the sixth dispatch is denied before transport. The execution returns zero answers, records the partial 71 terminal rows, and does not invoke direct fallback. All path/terminal traces validate.

## Decision

The four-constraint fixture confirms that feedback can change two decisions and save 40 rows with no extra transport calls. The neutral and tie controls show that extra local estimator work may produce no row savings, while the biased control shows that inaccurate feedback can add rows. Keep the feature opt-in; do not turn these synthetic scan counts into a production work threshold. A live estimator needs a bounded batch API and measured freshness/cost evidence before deployment.

## Reproduction and verification

From `research/cwq50-relational-execution`, use new output paths; the generator refuses to overwrite existing files:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_four_constraint_feedback \
  --output /private/tmp/cor-four-repro/summary.json \
  --trace-output /private/tmp/cor-four-repro/traces.json
cmp /private/tmp/cor-four-repro/summary.json web/cor-four-constraint-feedback.v1.json
gzip -dc web/cor-four-constraint-feedback-traces.v1.json.gz \
  > /private/tmp/cor-four-repro/committed-traces.json
cmp /private/tmp/cor-four-repro/traces.json \
  /private/tmp/cor-four-repro/committed-traces.json
```

The summary stores the SHA-256 of the exact uncompressed trace JSON. The browser page validates that digest, the eleven scenario records, and trace event counts.

Verification completed with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q` (**193/193 passed**), `node --check web/cor-four-constraint-feedback.mjs` (passed), and `node --test web/*_smoke_test.mjs` (**70/70 passed**). `gzip -t web/cor-four-constraint-feedback-traces.v1.json.gz` passed. A fresh generator run reproduced the checked-in summary and decompressed traces byte-for-byte. Summary SHA-256: `76d28ec006b18cc7932a29a4e0cb7709b1702932a926ba43cca330be3dcad40a`; compressed trace SHA-256: `390e6d16ba604fc5fe6cfea69573f871837e5c66f1b6b5ec01991d6a4ab41745`; uncompressed trace SHA-256: `caa3e4bea1b8d9dc1510b29e638a56b20342316038a62edb0966c3512bc4c65f`.

## Limits

- These are controlled synthetic set overlaps, not frozen-CWQ accuracy results or benchmark gains.
- Local triple visits are not endpoint graph scans, request latency, transfer, or billing.
- The adverse estimate is injected deliberately and is not sampled from a live service.
- No CWQ, Fresh50, gold labels, holdouts, OpenAI, or live SPARQL were used. Fresh50 remains a separate retrospective diagnostic cohort.
