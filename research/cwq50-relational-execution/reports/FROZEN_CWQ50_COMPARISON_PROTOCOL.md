# Frozen CWQ-50 relational executor comparison protocol

**Status: protocol draft; no live run is authorized or scheduled.**

## Frozen scope and current evidence

- Cohort: the existing ordered CWQ-only train development cohort of 50 question IDs.
- Recorded manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`.
- Keep the manifest order, IDs, question text, topic entities, and gold answers byte-for-byte unchanged. Do not add Fresh50 questions, remap IDs, inspect or use sealed holdouts, or tune on gold.
- The current local reuse audit records no eligible saved predictions for either baseline CoR or TGAR (0/50 each). Missing predictions are unavailable evidence; they are not scored as errors.
- Historical Fresh50 remains a separate mixed CWQ/GrailQA retrospective cohort and is excluded from every table and denominator in this protocol.
- The exact manifest bytes are available read-only in the approved earlier research worktree and were verified against the recorded SHA-256. The manifest contains gold-answer ID/label columns; the offline harness reads only ordinal and question ID after verifying its full-byte hash. A gold-free question/topic projection is now available at `data/cwq50_gold_free_plan_inputs.jsonl` (SHA-256 `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`). Eligible predictions, actual typed plans, an approved scorer/configuration bundle, and paired outputs remain unavailable. See the [readiness report](CWQ50_EVALUATION_READINESS.md) and [harness contract](FROZEN_CWQ50_HARNESS.md).
- The primary harness compares relational per-atom control with conjunction treatment; it does not treat prediction-only CoR/TGAR outputs as execution controls. An eligible control must include the exact frozen plan, complete typed answers, trace-linked provenance, completeness state, and a hash-matched request ledger. The separate pinned CoR reference baseline remains unavailable at 0/50.

## Comparison question

Does the typed relational executor preserve or improve complete-answer quality when it executes a fixed, gold-free CoR path-and-constraint plan, and what cost or failure changes accompany that behavior?

## Paired conditions

1. **Reference:** pinned CoR version using its existing answer path and query behavior.
2. **Relational control:** the same gold-free topic, candidate path, and typed terminal plan executed through the relational executor with per-atom terminal queries.
3. **Relational treatment:** the same typed plan and path seed executed through the same adapter with opt-in terminal conjunction pushdown.

The primary architecture comparison is the paired relational control/treatment. Freeze each generated typed plan once, then replay that identical plan in both arms. The pinned CoR reference is a separate compatibility baseline; do not attribute a reference-versus-relational difference to query fusion because plan compilation and execution also differ.

Conjunction pushdown changes physical dispatch, not logical constraints. On complete runs, typed answer bindings, multiplicity, and per-atom provenance must match between the relational control and treatment. The benchmark can reveal a difference in scored predictions only when an arm fails, times out, or is stopped by a predeclared execution budget; do not frame it as improved reasoning. Record complete-run answer quality separately from completeness and operational outcomes. The offline two-request cap is a synthetic demonstration only and does not set a live CWQ request budget.

The executor currently receives caller-supplied `RelationAtom` constraints. A gold-free builder interface is available in `evaluation/plan_generation.py`, but no semantic provider or actual cohort plan set exists. Pin the provider and configuration before a paired run; generate the plan once and give the identical plan-set bytes to both conditions. Do not include gold or evaluator output in generation inputs.

Run the same 50 question IDs in manifest order. Use the same model/provider/version, decoding parameters, prompts, retry behavior, endpoint/KG snapshot, and answer formatting where applicable. Pin all source commits and configuration hashes before any request. One paired outcome must be recorded for each question and each condition.

## Output and scoring

For each question-condition pair, retain a gold-free record containing the question ID, selected topic and relation path, typed constraint plan, answer entity IDs, completeness state, terminal query order, request/attempt count, estimator calls and work, physical response-row count, captured result-row count, query-byte count, elapsed time, and failure classification. Hash and preserve the complete trace and request-attempt ledger. Per-atom source row IDs and fused-query solution row IDs identify observed query-result rows; logical RDF triple IDs reconstructed from typed bindings must be labeled as reconstructed and must never be described as endpoint-returned per-triple IDs. Keep gold in the evaluator boundary; generation and planning code must not read it.

Before a live run, pin and hash the official CWQ scorer or an explicitly selected ID-normalization/scoring implementation. Report paired exact answer-ID-set match and macro precision/recall/F1; report Hits@1 only if output ranking is defined and frozen. Score complete empty predictions normally. Keep incomplete, failed, timed-out, and budget-stopped cases visible as separate states; do not silently treat an aborted run as a complete 50-question result. Publish paired per-question outcomes, aggregate deltas, and uncertainty summaries without exposing gold in generation artifacts.

## Cost and stop gates

This is not a request for permission to execute. The existing live-run audit leaves model identity, provider pricing, retries, endpoint version, scorer, and per-question request distributions unresolved. Consequently a defensible maximum request count, token ceiling, SPARQL-attempt ceiling, and spend ceiling cannot yet be stated. Do not start a live run until those fields are pinned, metered in an offline dry run, and submitted as a separate approval request with:

- the exact dataset and manifest hash;
- model/provider and model version;
- maximum model requests, input/output tokens, physical SPARQL attempts, and spend;
- retry and timeout ceilings;
- permitted endpoint/KG snapshot;
- stop conditions for hash mismatch, unmetered attempt, cap exhaustion, incomplete result, or unexpected network target.

Stop before generation if the cohort fingerprint differs, any gold or holdout data is visible to a generator, the cost meter is missing, or the approved limits cannot be enforced. Do not access any holdout in this comparison.

## Interpretation boundary

Only the paired frozen-CWQ run can support a CWQ performance claim. The synthetic sweep in [`COR_MOCK_SPARQL_ROBUSTNESS.md`](COR_MOCK_SPARQL_ROBUSTNESS.md) demonstrates adapter/executor behavior and cost counters; it does not count toward the 50 questions and must not be pooled with CWQ or Fresh50 results.
