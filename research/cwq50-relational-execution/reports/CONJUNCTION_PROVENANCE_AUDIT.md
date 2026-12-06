# Conjunction result and provenance audit

## Scope

This audit checks the bounded fused-query path and the shared trace contract. It is an offline correctness review using hand-built typed RDF fixtures; it is not a CWQ result or a performance experiment.

## Findings and fixes

- A fused BGP returns joined solution mappings. It does not return a separate physical result-row ID for every RDF triple pattern. `BindingRow.source_row_ids` now contains the observed query-row ID only.
- Per-atom identities are emitted separately as `logical_reconstructed_rdf_triple`. Each record carries typed physical subject/object terms, the relation and direction, the observed query-row ID that supports the reconstruction, and `physical_triple_observed: false`.
- Logical triple identity is a digest of the typed subject, relation, and typed object. Repeated identical atoms in a plan remain separate provenance entries but refer to the same logical triple identity.
- Fused mappings are defensively deduplicated using full typed bindings. The adapter keeps the raw transport response-row count beside the distinct mapping count. Stable query-row IDs no longer vary with duplicate occurrence order.
- Atom provenance now follows the same explicit contract for per-atom queries, so paired runs can compare logical triple evidence while retaining their different observed query-row IDs.
- The trace validator rejects provenance that is detached from an observed result row, misstates relation direction, changes typed RDF terms, or claims that a physical per-triple row ID was returned.
- A binding variable named `score` remains valid plan data. Evaluator score fields elsewhere in the trace remain blocked by the gold-free trace check.

## Audited edge cases

The added fixture checks repeated relation patterns, duplicate raw solution mappings, reverse physical direction, integer and string literals with distinct lexical/datatype identity, two witnesses for one answer, complete empty output, row-limit truncation, wrong RDF kind, and multi-witness per-atom provenance. It also checks that a fabricated physical-triple observation is rejected by trace validation.

The bounded test confirms that a complete empty response is distinct from failure, and that a truncated multi-witness response emits no partial answers. Query source IDs continue to identify observed solution mappings; reconstructed triple IDs do not enter `source_row_ids`.

## Interpretation correction

The earlier conjunction report described five source rows for both strategies. The corrected accounting is:

| Strategy | Observed query rows per complete final binding | Logical terminal atom identities |
| --- | ---: | ---: |
| Per-atom | 5 (one path result plus four atom results) | 4, reconstructed from typed mappings |
| Fused BGP | 2 (one path result plus one joined BGP result) | 4, reconstructed from the BGP mapping |

The two strategies preserve the same typed terminal bindings and logical triple identities in the controlled fixtures. Their observed query-row IDs are expected to differ because they execute different query schedules. No endpoint-returned per-triple identifiers are claimed.

## Limits

The fixtures verify deterministic adapter and executor behavior only. They do not establish endpoint completeness, endpoint-returned row uniqueness, Freebase semantics, remote query planning, or CWQ accuracy. The adapter's existing truncation policy is conservative: a raw response above the row cap remains truncated even if duplicates would reduce its distinct mapping count below the cap.
