# CoR feedback across seeded four-filter overlaps

## Question

The previous four-constraint fixture showed a 40-row reduction on one gain pattern, no reduction on two controls, and a 19-row regression from a deliberately wrong estimate. This sweep asks how exact iterative feedback behaves across a broader, deterministic set of overlap patterns while holding each relation's global cardinality fixed.

## Method

The runner executes the repository's actual offline `CoRAgent` path and typed relational adapter for **60** fixed-margin fixtures: 20 independent, 20 nested-positive, and 20 mixed-overlap cases. Each has 512 path candidates, four terminal constraints, and 2,560 triples. Profession/nationality/region/department global counts stay at 100/60/70/50 in every fixture. A deterministic SHA-256 ranking creates the sets; candidate zero is a known shared answer so every complete run tests the whole conjunction.

Each fixture compares source order, one-shot path-conditioned order, and exact iterative bound-statistics feedback. Every run has a six-dispatch cap, uses the same synthetic graph and answer, and validates its path and terminal traces. The summary records each run's order, returned rows, calls, answer and lineage digests, local estimator work, and trace digest. The compressed trace archive retains full path/terminal traces for seed 00 in each overlap mode and each strategy (nine scenario pairs). All 180 runs validate their traces during generation; the retained traces independently validate against their per-run digests.

## Results

Rows saved means path-conditioned terminal response rows minus iterative-feedback terminal response rows.

| Overlap mode | Fixtures | Feedback wins | Ties | Regressions | Mean rows saved | Median rows saved | Range |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Independent | 20 | 8 | 12 | 0 | 1.3 | 0 | 0–8 |
| Nested-positive | 20 | 0 | 20 | 0 | 0 | 0 | 0 |
| Mixed | 20 | 10 | 10 | 0 | 24.5 | 24.5 | 0–49 |
| All | 60 | 18 | 42 | 0 | 8.6 | 0 | 0–49 |

All 180 schedules completed in six transport calls and preserved answer count, answer-ID digest, multiplicity digest, and lineage-shape digest within each fixture. The exact-estimate sweep had no row-work regressions. Independent overlaps usually tied and had small gains; nested-positive overlaps always tied; the mixed-overlap schedule produced the largest gains. These modes are constructed stress patterns, not a sample of Freebase or a probability estimate for real questions.

Path-conditioned planning uses two full synthetic graph passes per run. Iterative feedback uses four, adding **5,120 triple visits** and **12,800 candidate-atom checks** per fixture. These statistics estimate local fixture work only. In the preceding four-constraint adverse-estimate control, deliberately incorrect feedback increased rows **72→91**; exact-estimate non-regression in these 60 fixtures does not establish robustness to stale or noisy live statistics.

## Decision

Keep iterative feedback opt-in. The sweep supports a conditional statement: exact intermediate counts can save rows under mixed overlaps without increasing transport calls, but most independent fixtures tie and nested fixtures do not benefit. Additional local estimation work is fixed in this fixture and not negligible relative to a run. The deliberately biased control still shows a meaningful regression mode. No evidence here justifies a production default, work threshold, or benchmark-gain claim.

## Reproduction and verification

From `research/cwq50-relational-execution`, use fresh output paths; the generator refuses to overwrite existing files:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_feedback_overlap_robustness \
  --output /private/tmp/cor-overlap-repro/summary.json \
  --trace-output /private/tmp/cor-overlap-repro/traces.json
cmp /private/tmp/cor-overlap-repro/summary.json web/cor-feedback-overlap-robustness.v1.json
gzip -dc web/cor-feedback-overlap-robustness-traces.v1.json.gz \
  > /private/tmp/cor-overlap-repro/committed-traces.json
cmp /private/tmp/cor-overlap-repro/traces.json \
  /private/tmp/cor-overlap-repro/committed-traces.json
```

Verification completed with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q` (**199/199 passed**), `node --test web/*_smoke_test.mjs` (**70/70 passed**), `python3 -m py_compile diagnostics/offline_cor_feedback_overlap_robustness.py diagnostics/offline_cor_four_constraint_feedback.py` (passed), and `gzip -t web/cor-feedback-overlap-robustness-traces.v1.json.gz` (passed). A second fresh 60-fixture run reproduced both the summary and decompressed representative traces byte-for-byte.

Summary SHA-256: `1f7b99fe6ce2e15e6fee9bb4578801f44eb4938f84903c38adca922caed79d2b`; compressed trace SHA-256: `54bb12446683233e4b4f37814b0da8fd8d1179502d19f2838272981abaebd11a`; uncompressed trace SHA-256: `e3e356dd4c49896f4ca477876ecb58a4e9d43047138780eb700b7d4f713550b0`.

The first aggregate-generation attempt completed its runs but failed in the final validator because it split trace keys at the last underscore, which is part of two strategy names. The validator now matches a known strategy suffix; the following fresh generation passed all invariants and reproduced these artifacts. The failed attempt wrote no outputs.

## Limits

- The 60 fixed-seed synthetic fixtures do not establish CWQ or Fresh50 accuracy, benchmark gain, or a probability distribution for real graph neighborhoods.
- Local rows, graph passes, and atom checks are not remote graph scans, freshness, latency, transfer, or billing.
- The synthetic executor and transports make zero graph, OpenAI, or SPARQL requests. No cohort rows, gold answers, holdouts, or historical Fresh50 results were used.
