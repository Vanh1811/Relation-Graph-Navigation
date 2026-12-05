# Decision Log

## 2026-12-06 — Integrate terminal answer constraints with CoR

- **Observed:** The typed executor had no reasoning-path call site. The repository's `CoRAgent.answer` performs relation-path reasoning at each DFS depth, so applying answer predicates inside every `entity_search` call would incorrectly filter intermediate candidates.
- **Decision:** Add an optional adapter to the real CoR agent. It supplies complete path candidates for the existing Forward/Stop decision and supplies the typed constraint result separately. Apply constraints only after CoR selects a terminal Stop or Constraint action. Reject constrained answers outside the path set and suppress terminal output when path or constraint evidence is incomplete. Keep the default path unchanged when the adapter is absent.
- **Fixture boundary:** Use hand-authored synthetic triples and deterministic service overrides. Cover reverse and forward CoR directions, a mixed-direction two-hop path, shared answer-variable predicates, a complete path with truncated terminal constraints, and a truncated path. No cohort labels or gold-derived ranking rules enter the planner.
- **Evidence gate:** The integration is demonstrated when the real `CoRAgent.answer` loop sees unfiltered intermediate candidates, returns the same complete typed URI set as the executor after Stop, preserves default no-adapter behavior, validates complete traces, and makes no external requests.
- **Observed result:** The single-hop fixture yields 3 path candidates and 1 constrained answer. The two-hop fixture keeps 2 intermediate candidates for the Forward decision and yields 1 terminal answer after reverse-then-forward traversal. A complete path with a truncated constraint scan returns `INCOMPLETE_EXECUTION`, no answer, and no direct-generation fallback. An explicit selection containing one approved name, one rejected candidate, and one unknown name returns only the approved ID. A complete empty constraint result returns `NO_RELATIONAL_ANSWER` without direct generation. A duplicate display name preserves both approved URI IDs. The local archive audit found 0/50 saved CoR/TGAR predictions or traces; the available offline replay records are Fresh50-only. No combined CWQ data was opened.
- **Next:** Defer answer-predicate execution until CoR chooses a terminal path, then measure query counts on a deterministic synthetic multi-hop graph. Keep path candidates available for every Forward/Stop decision, retain complete traces, and do not make live OpenAI/SPARQL calls.

## 2026-12-06 — Defer answer predicates to CoR terminal decisions

- **Observed:** CoR needs unfiltered path candidates at each DFS prefix to choose `Forward` or `Stop`. Eagerly running answer predicates at every prefix repeats atom queries even though only the terminal path can produce an answer. Deferring predicates requires a second read of the selected path after `Stop`.
- **Decision:** Execute path-only plans at each prefix. After `Stop` or `Constraint`, rerun the selected path with typed answer predicates on the shared URI variable. Retain each complete per-execution trace. Compare terminal path IDs to the exact IDs shown to the reasoner; return `INCOMPLETE_EXECUTION` if they differ.
- **Observed result:** On one fixed synthetic two-hop graph, both schedules emit `m.manager1`. Terminal-only scheduling uses **9** in-memory atom queries versus **10** when predicates execute at each prefix. The one-hop schedule uses **5** versus **4**, an extra query from rereading the path. A graph-change control confirms that a changed candidate set fails closed. The baseline path query is now included in the terminal trace, which validates with 13 events for the main fixture.
- **Interpretation:** The two-hop result is a small reduction in local adapter operations, not remote request count, latency, spend, accuracy, or benchmark gain. The one-hop regression is material to the design and must remain visible. Operation counts may differ on adapters that batch relation atoms.
- **Next:** Measure the query-count curve at greater CoR path depth and investigate reusing terminal path bindings as a typed input to constraint evaluation. Preserve typed IDs and provenance; stop or revise if reuse weakens completeness or snapshot checks.
- **Restrictions:** Keep the frozen CWQ-50 unchanged; do not substitute Fresh50; no live OpenAI/SPARQL calls; no holdout access.

## 2026-12-06 — Measure terminal-only scheduling at three hops

- **Observed:** The two-hop fixture saves one of ten adapter atom calls; a one-hop case adds one call because the terminal path is reread. The small two-hop result alone is not enough to support a broad efficiency claim.
- **Decision:** Add an actual three-hop `CoRAgent.answer` fixture and compare terminal-only scheduling with eager constraint execution at each prefix on the same fixed graph. Require identical terminal URI IDs and complete traces for every prefix and terminal execution.
- **Observed result:** The three-hop path makes **14** adapter atom calls under terminal-only scheduling (`1 + 2 + 3` prefix reads, then `8` terminal calls), versus **18** eager calls (`4 + 6 + 8`). Both return `m.city1`; the fixture saves **4/18 (22.2%)**. The two-hop result remains **9 vs 10**, and the one-hop overhead remains **5 vs 4**. All three are synthetic adapter operations.
- **Interpretation:** Predicate deferral's savings grow with the number of nonterminal prefixes in this fixed schedule, but the terminal path reread still incurs avoidable work. The results do not establish real backend requests, batching, cost, latency, path-depth distribution, or CWQ answer improvement.
- **Next:** Implement or prototype a typed binding-table input that reuses terminal path rows for constraint joins, then verify exact URI IDs, source query/row lineage, completeness suppression, and graph snapshot behavior. Compare the same one-, two-, and three-hop fixtures before and after reuse.
- **Restrictions:** Keep the frozen CWQ-50 unchanged; do not substitute Fresh50; no live OpenAI/SPARQL calls; no holdout access.

## 2026-12-06 — Reuse typed terminal path bindings

- **Commit:** `16ca01b61302c19096a56041ef3573dc7a04951e` ([GitHub](https://github.com/Vanh1811/Relation-Graph-Navigation/commit/16ca01b61302c19096a56041ef3573dc7a04951e)).
- **Hypothesis:** The terminal constraint plan can natural-join against the path `BindingRow`s CoR already retrieved, retaining source query/row lineage while avoiding a repeated path scan.
- **Decision:** Pass an opaque path seed through the CoR terminal adapter; validate its compiled path identity and graph snapshot hash before querying; fail closed on stale or incomplete seeds. Keep a compatibility path for adapters that do not provide seeds.
- **Observed result:** Fixed synthetic fixtures return identical answer IDs while calls fall from **4→3**, **10→5**, and **18→8** at one, two, and three hops. A graph mutation with unchanged cached path IDs is detected by snapshot hash and causes zero terminal atom calls. Focused Python suites pass (**44** relational, **51** combined executor/adapter/CoR, **40** planner/trace/budget); browser checks pass (**8** CoR, **6** relational demo).
- **Limits / next:** Synthetic call counts are not benchmark or remote-cost evidence; no CWQ cohort or live endpoint was used. Next, compare seeded execution with an independent deterministic full-path oracle across mixed directions, duplicates, literals, empty results, and incomplete responses.
- **Restrictions:** Preserve the frozen CWQ-50; keep Fresh50 separate; no holdouts and no live OpenAI/SPARQL without explicit approval.

## 2026-12-06 — Differentially verify path-seed correctness

- **Observed:** Seeded terminal joins match a full-plan reference on every forward/reverse direction pattern for synthetic paths of one, two, and three hops. Typed literal identity, source path lineage, complete-empty behavior, and truncated-result suppression are also exercised.
- **Decision:** Accept the path-seed integration for continued offline adapter work. Require typed result and lineage parity to remain part of adapter-level tests; do not infer production completeness from the in-memory fixture.
- **Evidence:** Commit `6742b8fd803e79ea03a16d144f964c02c994319e` ([GitHub](https://github.com/Vanh1811/Relation-Graph-Navigation/commit/6742b8fd803e79ea03a16d144f964c02c994319e)); 46 relational tests, 51 executor/adapter/CoR tests, 40 planner/trace/budget tests, 14 demo tests, and browser checks (8 CoR, 6 relational) passed. No cohort or live endpoint was used.
- **Next:** Inspect the existing `KGBackend` contract and implement an injected-mock `QueryAdapter` with deterministic query rendering, typed result parsing, and conservative cap/timeout completeness. No network request is authorized by this decision.

## 2026-12-06 — Add the typed SPARQL atom adapter

- **Observed:** The existing `KGBackend.execute_sparql_with_meta` returns rows and status/timeout metadata but no exact total-row count or graph snapshot token. The typed executor can still validate query rendering, typed SPARQL JSON parsing, and cap/error suppression through an injected transport.
- **Decision:** Add `RelationalSparqlAdapter` as an atom-level adapter with deterministic `SELECT DISTINCT`, one-row lookahead, strict typed parsing, and fail-closed transport states. Do not treat mock results as endpoint evidence or use path seeds across a backend without a snapshot token.
- **Evidence:** Commit `c44af18869297a12a0d9729f863d562238a50363` ([GitHub](https://github.com/Vanh1811/Relation-Graph-Navigation/commit/c44af18869297a12a0d9729f863d562238a50363)); 14 adapter tests and 65 combined executor/adapter/CoR tests passed. The synthetic two-atom plan emits only `m.alice` from `m.alice`/`m.bob` path candidates and preserves both query IDs. The capped fixture emits no answer.
- **Next:** Run the existing CoR answer loop through a fixed mock KGBackend transport and explicitly enforce snapshot-token requirements for path-seed reuse. No live endpoint call is authorized by this decision.
