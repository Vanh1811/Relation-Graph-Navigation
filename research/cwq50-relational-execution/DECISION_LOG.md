# Decision Log

## 2026-12-06 — Move from executor contract to CoR-path integration

- **Observed:** The typed plan, complete binding-row executor, deterministic in-memory graph adapter, conjunction planner, and trace projection are implemented and pass focused offline tests. They are not called by an existing reasoning path. The repository root contains `chain_of_relations.methods.cor.agent.CoRAgent`; the phase-local pinned I41 snapshot is absent.
- **Decision:** Integrate at CoR's `entity_search` seam through a phase-local bridge. Compile the actual CoR relation chain and explicit relation constraints into one typed plan, optimize it from synthetic graph statistics, and return only complete executor answers to the CoR answer loop.
- **Fixture boundary:** Use hand-authored synthetic triples and deterministic relation selection. Include forward and reverse path semantics, shared answer-variable constraints, and an incomplete-query case. No cohort labels or gold-derived ranking rules enter the planner.
- **Evidence gate:** The integration counts as demonstrated only if the existing `CoRAgent.answer` path returns the same typed URI set as direct relational execution, constraints remove nonmatching path candidates, trace validation passes, and the run makes no model or graph calls.
- **Next:** Commit the audited offline executor bundle, then implement the bridge and end-to-end synthetic integration. Keep CWQ-50 frozen, Fresh50 separate, and live OpenAI/SPARQL access unauthorized.
