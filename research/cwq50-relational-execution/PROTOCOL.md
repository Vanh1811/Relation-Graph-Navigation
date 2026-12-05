# CWQ-50 Review Protocol

## Purpose and claim boundary

This phase establishes a fixed CWQ development cohort and a question-level review surface for saved CoR, TGAR and future method artifacts. The cohort is exposed development/diagnostic data. It is not an independent or confirmatory test set. Repeated work on it cannot establish generalization.

This bootstrap does not change CoR/TGAR execution, prompts, routing, selection, scoring, or architecture. It does not run model inference, API calls, SPARQL, rescoring, or external search.

## Frozen cohort

- Dataset/split: CWQ train only.
- Size: 50 unique question IDs, ordered by `ordinal` 1–50.
- Manifest: `data/cohort_manifest.csv`; exact bytes use UTF-8 without BOM, LF line endings, and the committed column order.
- Fingerprint: `data/cohort_manifest.sha256` is SHA-256 of those exact CSV bytes.
- Selection source: Iteration 38's gold-free local exposure ledger, filtered to CWQ train rows marked `ELIGIBLE_LOCALLY_EXPOSURE_SCREENED`.
- Exclusion: all CWQ train IDs marked `holdout` in the Iteration 39 cohort manifest were excluded before any corresponding source row was parsed.
- Duplicate handling: identical normalized-question hashes are grouped; each group retains the ID with the smallest deterministic rank.
- Ranking: SHA-256 of `cwq50-relational-execution-selection-v1`, a NUL byte, and the question ID; sort ascending by digest, then by question ID; freeze the first 50.
- Selection inputs: question ID and normalized-question hash only. Gold answers, model outputs, scores and failure labels did not affect selection.
- Integrity check: each selected source question's UTF-8 SHA-256 matched the Iteration 38 ledger.

The manifest is immutable for this phase. Any necessary correction requires a documented protocol amendment, a new versioned manifest, and preservation of this original fingerprint. Do not substitute IDs or edit question/gold fields in place.

## Exposure and source rules

The Iteration 38 audit found 417 CWQ train records that passed its local exposure screen after reviewing 2,412 local text-like files and 65,796 extracted historical question strings. It reported no near-duplicate flags among the remaining pool under its threshold. The current 50 were chosen from that pool after excluding the eight later Iteration 39 CWQ holdout IDs.

This is a local historical screen, not proof of global independence. The manifest records the later-history limitation per case. The I39 pilot and holdout have no overlap with these 50. Historical exact-ID searches in the extant I39–I49 result directories found no saved method outputs for the selected IDs; the IDs appear in I39's exposure-audit inventory only. External, manual, unindexed or later artifacts may not be represented by those scans.

The source split report identifies 2,321 CWQ train and 1,199 CWQ test records and no CWQ dev split; split labels were derived from `WebQTrn`/test ID prefixes. This phase uses only the local training projection. The official/test split is excluded. The source projection is ignored local data in the preserved legacy checkout and is not copied into this branch.

## Prediction and trace ingestion

Use saved artifacts only unless a separate finite live-run plan is explicitly authorized. A result is eligible for import only when its exact CWQ question ID, split, method/version, run and source can be established. Method statuses are `MISSING`, `PARTIAL`, `REUSED_VERIFIED`, `NEW_RUN`, or `INVALID`; an unexecuted method is `status: MISSING` with `execution_state: NOT_RUN`. Do not substitute a nearby case, infer predictions from a trace, or rerun a method.

Record per method:

- method/version, run ID, source reference and source hash;
- prediction IDs and labels;
- scorer/version and Hits@1/F1 only when already computed under the same frozen contract;
- relation decisions, query IDs, branch-local candidates, merge candidates, terminal candidates, selected IDs and emitted IDs when present;
- trace pointers, completeness, truncation and missingness as recorded.

For each trace stage, absence of an event means `not recorded`. An event with `recorded: true` and an empty `values` array means `recorded · empty`. Trace completeness is labeled `MISSING`, `COMPLETE`, `TRUNCATED`, `PARTIAL`, or `UNKNOWN` only from explicit evidence. Do not infer completeness from a short list. A gold entity appearing in an intermediate list proves membership only; it does not establish that all question constraints or types were satisfied.

The review bundle currently has no matched predictions or trace events. Any future bundle import must match the exact frozen manifest fingerprint, 50 IDs and order. Reviewer annotations are stored separately and cannot modify the manifest, gold or method output.

## Review procedure

Use the gold-blind toggle while assigning provisional trace labels. A reviewer may edit category, evidence confidence (`VERIFIED`, `SUSPECTED`, or `UNDETERMINED`), note and evidence pointer. Those fields are local annotations, not verified mechanisms. Keep `UNDETERMINED` where saved evidence is incomplete. Reveal gold only after provisional labels are locked by the research owner.

Pairwise CoR/TGAR summaries use cases with both methods' already-recorded correctness values. Show the matched denominator beside wins, losses and ties. Repeated runs do not increase the unique-question denominator. With no paired scores, report denominator 0 and do not report an accuracy comparison.

## Failure categories

`QUESTION_INTERPRETATION`, `RELATION_GROUNDING`, `PLAN_EXPRESSIVITY`, `BINDING_OR_MERGE`, `ANSWER_SELECTION`, `ANSWER_SERIALIZATION`, `RESOURCE_OR_TRANSPORT`, `EVALUATION_ALIGNMENT`, and `UNDETERMINED`.

## Review bundle schema

See `data/review_bundle.json`. Each case keeps immutable cohort fields, method result objects, trace events, and separate reviewer fields. Import rejects a changed cohort hash, row count, ordering, ID, question, or gold answer set. The app does not load demo rows.
