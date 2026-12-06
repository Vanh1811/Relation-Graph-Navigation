# Frozen CWQ-50 relational executor comparison protocol

**Status: protocol draft; no live run is authorized or scheduled.**

## Frozen scope and current evidence

- Cohort: the existing ordered CWQ-only train development cohort of 50 question IDs.
- Recorded manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`.
- Keep the manifest order, IDs, question text, topic entities, and gold answers byte-for-byte unchanged. Do not add Fresh50 questions, remap IDs, inspect or use sealed holdouts, or tune on gold.
- The current local reuse audit records no eligible saved predictions for either baseline CoR or TGAR (0/50 each). Missing predictions are unavailable evidence; they are not scored as errors.
- Historical Fresh50 remains a separate mixed CWQ/GrailQA retrospective cohort and is excluded from every table and denominator in this protocol.

## Comparison question

Does the typed relational executor preserve or improve complete-answer quality when it executes a fixed, gold-free CoR path-and-constraint plan, and what cost or failure changes accompany that behavior?

## Paired conditions

1. **Control:** pinned CoR version using its existing answer path and query behavior.
2. **Treatment:** the same CoR model, prompts, relation discovery, candidate path, topic entity, and typed plan input, with terminal constraints executed through the typed relational executor and configured adapter.

The executor currently receives caller-supplied `RelationAtom` constraints. A shared, gold-free plan-generation procedure must be pinned before a paired cohort run; otherwise the treatment would change both plan generation and execution and could not isolate the executor. Record the generated plan for both conditions without including gold or evaluator output in generation input.

Run the same 50 question IDs in manifest order. Use the same model/provider/version, decoding parameters, prompts, retry behavior, endpoint/KG snapshot, and answer formatting where applicable. Pin all source commits and configuration hashes before any request. One paired outcome must be recorded for each question and each condition.

## Output and scoring

For each question-condition pair, retain a gold-free record containing the question ID, selected topic and relation path, typed constraint plan, answer entity IDs, completeness state, terminal query order, request/attempt count, estimator calls and work, returned-row count, query-byte count, elapsed time, and failure classification. Keep gold in the evaluator boundary; generation and planning code must not read it.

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
