# Local KGQA Research State Handoff

**Audit date:** 2026-12-05, 11:01 SGT
**Scope:** Read-only audit of the dedicated local research checkout, bounded offline checks, and this report. No live model, graph, SPARQL, or other network requests were made. No existing source, result, manifest, or history was changed.

## Copy/paste summary for ChatGPT

Please continue the KGQA research from the evidence below. The active checkout is `/Users/vietanh/Desktop/fyp/Chain-of-Relations-cwq50-relational-execution`, branch `research/cwq50-relational-execution-2026-12-02`. The initial sync commit `ca22646f3704e03a1a990c23d606e3efd1796eca` contains this handoff and the progress log; GitHub now verifies that exact commit on the branch, which tracks `origin`. Most other research files remain untracked. The target repository's `main` has no common ancestor with this research branch, so it is not PR-ready until ancestry is reconciled. `main` was not changed.

There are two distinct datasets. The new frozen development cohort is 50 unique CWQ train questions (`data/cohort_manifest.csv`, SHA-256 `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`). Exact-ID reuse found 0/50 CoR and 0/50 TGAR predictions or traces; this is missing data, not 0% accuracy. The separate historic Fresh50 is 25 CWQ + 25 GrailQA, with canonical Hits@1 CoR 25/50, TGAR v1.1.3 29/50, CFP 27/50. Its 12-case offline selector replay is S0 5/12, S1 5/12 (0/7 target failures rescued, 0/5 controls regressed), and S2 not testable from archived evidence. The other 14 historic TGAR misses lack the binding/merge evidence needed to locate the first loss.

The current CoR implementation searches relation chains and selects returned candidates, but there is no integrated typed relational plan or binding-row join executor. The phase has a trace schema and pinned-method adapters/fixtures; the adapter still marks shared binding and merge evidence partial. Offline checks passed: phase suite 24/24, Fresh50 Python suite 12/12, and CWQ review-page Node smoke suite 6/6. The separate Fresh50 UI smoke test was not run because it loads gold-bearing archived case data. Browser rendering remains untested.

Recommended next mission: implement a deterministic, fake-backend typed binding/relational executor with complete query-row lineage, joins, completeness states, and terminal ID emission; test it offline before integration or any accuracy claim. Decisions for later work: plan/executor semantics and initial method scope; whether to request a separately capped model/Freebase run; and whether/when an authorized user wants to commit or push this local branch. No holdout access is needed for the offline milestone.

## 1. Executive summary

- **VERIFIED — Git:** dedicated worktree is on the expected local research branch at `f925579`; it had no upstream or matching remote-tracking ref. Target branch was absent remotely; target `main` has a separate root.
- **VERIFIED — research state:** before writing this report, all 185 status entries were untracked files under `research/`; no tracked or staged diff existed. This checkpoint stages only this report and its progress log.
- **VERIFIED — new cohort:** the frozen 50-row CWQ train manifest is intact; exact-ID CoR/TGAR result and trace coverage is 0/50 each.
- **VERIFIED — historic evidence:** mixed Fresh50 results and the later offline replay are distinct from the new CWQ-50; the replay produced no S1 improvement and cannot test S2.
- **VERIFIED — implementation:** no end-to-end typed relational executor exists in the active method path; current trace code records or projects evidence but does not execute joins.
- **VERIFIED — offline checks:** 24 phase tests, 12 replay Python tests, and 6 CWQ UI contract tests passed in their documented offline setups.
- **NOT TESTED:** Fresh50 renderer smoke test and browser rendering; the renderer test reads gold-bearing archived cases, and no server was launched.
- **BLOCKED:** a paired CWQ-50 baseline requires a gold-isolated runner, frozen scorer/config, complete trace contract, and separately approved finite model/KG budgets.
- **Recommendation:** build and fixture-test the typed, binding-preserving executor offline before running another selector or live experiment.

## 2. Git, worktree, and preservation

**VERIFIED — dedicated checkout:** `git rev-parse --show-toplevel` resolves to `/Users/vietanh/Desktop/fyp/Chain-of-Relations-cwq50-relational-execution`. At the start of this audit, branch `research/cwq50-relational-execution-2026-12-02` was at `f92557913271ad4b8eeb5046a206a8c1b4ffb2ff`, with visible ancestry `f925579` (“fixed: project root”, 2026-04-21) and `0696eb0` (“Initial commit: Chain-of-Relations”, 2026-04-21). The sync added checkpoint commit `ca22646f3704e03a1a990c23d606e3efd1796eca` on that branch.

**VERIFIED — tracking and remote state:** before the first push the local branch had no upstream. At the time of the local audit, `origin` pointed to the original Chain-of-Relations repository and `relation-graph-navigation` pointed to the intended repository. During sync preparation, the aliases were reconciled: `origin` now points to Relation-Graph-Navigation, and the former source URL is preserved under `chain-of-relations-source`. Fetching the exact target branch initially returned “couldn't find remote ref”; `git ls-remote --heads origin` confirmed it was absent. The target repository has a `main` ref at `a9d203104680188e3bd3b663a215e05e4ac724a5`, with no common ancestor to the local research history. **VERIFIED after push:** the authorized branch was created, upstream tracking was set, and remote ref `research/cwq50-relational-execution-2026-12-02` matched commit `ca22646f3704e03a1a990c23d606e3efd1796eca`. Only that feature branch was pushed; `main` was not changed. The branch remains disconnected from `main`, so a normal compare/PR is not available until ancestry is reconciled in a separately authorized action. The user’s earlier report that the repository showed no commits is **USER-REPORTED** and is outdated for the live state now inspected: the repository has other branches and a `main` ref.

**VERIFIED — worktree state:** the dedicated worktree’s 185 pre-report status entries were all `??` under `research/`; `git diff --stat` and `git diff --cached --stat` were empty. The research artifacts are untracked, not ignored. This report and its progress entry were the only files in the sync checkpoint. At local handoff creation no commit or push had been made; the later checkpoint commit contains only those two files. The original project source files, including `chain_of_relations/methods/cor/agent.py`, have no tracked changes in this worktree.

**VERIFIED — legacy checkout preserved:** `/Users/vietanh/Desktop/fyp/Chain-of-Relations` remains on `research/transport-safety-repair` at `17c01d8a68b50f526046ccc8423859944b2ceaf7`; its pre-existing status was 9 modified and 54 untracked entries. It was inspected read-only and not changed. Historic Fresh50 archives under legacy `outputs/` are ignored by `.gitignore` and remain outside this share packet. In the dedicated checkout the cohort manifest and offline replay artifacts are untracked, not ignored.

## 3. Data inventory and result coverage

### Frozen new CWQ-50 development cohort

| Item | Verified local state |
|---|---|
| Manifest | `research/cwq50-relational-execution/data/cohort_manifest.csv`; SHA-256 `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f` |
| Count | 50 rows, 50 unique question IDs; dataset CWQ, split train; ordinals frozen 1–50 |
| Freeze receipt | `data/cohort_freeze_receipt.json`: status `FROZEN_DEVELOPMENT_COHORT`; manifest digest matches; selection did not use outcome or gold fields; eight later I39 holdout IDs were excluded before source rows were parsed. Holdout IDs are intentionally not repeated here. |
| Exposure | Protocol describes an I38 local exposure screen and says later project history was not fully audited. This is an exposed development/diagnostic cohort, not an independent test set. Global independence is **UNKNOWN**. |
| Gold-free inference projection | `data/inference_inputs.jsonl`, 50 inputs; SHA-256 `cb4b200dbaa87e456d3265165d84783f598d0f18bdca8a9f20f20e8a909d5f67`. Preflight records no gold, prediction, scoring, or reviewer fields. |
| Exact-ID saved results | CoR 0/50 usable predictions; TGAR 0/50. Both have 0/50 saved traces. No current CFP coverage was established. |
| Current scores | None. The 0/50 entries mean `MISSING` / `NOT_RUN`; missing predictions were not scored as wrong. There is no paired denominator or CWQ-50 accuracy result. |

The reuse scan covered extant I39–I49 result directories (I43 was absent). It also found 50 exact-ID entries in an I39 exposure inventory; those are exposure records, not predictions. `reports/BASELINE_01_DECISION.md` labels the state `TRACE_CONTRACT_INCOMPLETE`, with no frozen paired scorer/config and no approved run budget. The bundle `data/review_bundle.json` has schema `cwq50.review.v2` and contains gold-answer fields; this report gives metadata only and does not reproduce any answer values.

**VERIFIED — selection/protocol:** `PROTOCOL.md` says the cohort was selected from an I38 local exposure ledger using question ID and normalized-question hash with deterministic SHA-256 ranking; answers, model outputs, scores, and failure labels did not determine selection. It preserves the exact manifest and limits claims to development evidence. The source projection is ignored local data in the legacy checkout and was not copied into this checkout.

### Historic mixed Fresh50 — separate evidence, never pooled with CWQ-50

| Item | Verified local state |
|---|---|
| Cohort | 50 diagnostic development questions: 25 CWQ + 25 GrailQA; not the frozen CWQ-only cohort above |
| Canonical saved Hits@1 | CoR 25/50; TGAR v1.1.3 29/50; CFP / Phase 2.5.6 27/50 |
| Interpretation | Historical retrospective on a deliberately selected branch-necessary sample. It does not establish significance, generalization, or a new CWQ-50 baseline. |
| Offline replay | 12 fixed terminal-candidate cases: 7 TGAR misses + 5 both-correct controls. S0 5/12 Hits@1; S1 5/12; S2 has no score and is `NOT_TESTABLE_FROM_ARCHIVE`. |
| Paired S0/S1 | 0 wins / 0 losses / 12 ties; S1 rescued 0/7 target failures and regressed 0/5 controls. One unmapped saved label was rejected; six other failed choices remained valid-but-wrong candidate IDs. |
| Archived upstream 14 | 7 CWQ + 7 GrailQA. Twelve gold IDs were not observed in archived entity-search candidate lists; two appeared only in earlier searches. No case has a full retained branch trace. |

The audit files are present at `offline-replay/FRESH50_OFFLINE_REPLAY_RESULTS.csv`, `FRESH50_UPSTREAM_14_MATRIX.csv`, `FRESH50_SELECTOR_ABLATION.md`, and `FRESH50_OFFLINE_WORK_DECISION.md`. Row-level result and gold-bearing files are not included in the ChatGPT share packet. The older source archive hashes and paths are inventoried in `FRESH50_INPUT_INVENTORY.csv`; this audit did not read archived answer payloads to derive a new rule.

## 4. Implementation map: actual versus proposed

| Area | What is implemented | State and evidence |
|---|---|---|
| CLI and dataset loading | `chain_of_relations/run.py`: `prepare_dataset()` loads the combined dataset; `--question_id` filtering occurs later in `main()`. The CLI method choices include `tog`, `pog`, `cor`, `cot_prompt`, and `io_prompt`; TGAR/CFP are not selectable there. | **VERIFIED.** This runner reads records with gold before filtering and writes gold fields to its output. It is not a gold-isolated runner for the frozen cohort. |
| Model configuration | Runner requires `MODEL_NAME`; `llm_api.py` uses environment-based OpenAI-compatible client configuration, with optional base URL. No environment values were read for this audit. | **VERIFIED** from source; active provider/model availability and credentials are **UNKNOWN** and were not tested. |
| CoR path execution | `chain_of_relations/methods/cor/agent.py`: `CoRAgent.answer()` expands a relation chain with direction, searches target candidates, and uses LLM filtering/reasoning. `_map_answer_names_to_results()` maps answer labels to result IDs. | **VERIFIED.** It is a path/candidate workflow, not a typed relational plan executor. The mapping uses names; it does not provide a full ambiguity-aware, row-lineage contract. |
| Entity/relation schema | `chain_of_relations/schema.py` has `Entity` and `Relation` with identifiers, names/scores, relation direction, and optional endpoint entities. `tools/entity_search.py` projects target entity IDs/names/literals from a query. | **VERIFIED.** There is no integrated `Plan`, `Variable`, relation-atom, typed binding table, or relational query-result representation in this active path. Candidate projection loses complete shared-variable tuples needed to audit joins. |
| TGAR and CFP | TGAR appears in pinned I41 source and historical Fresh50 artifacts; CFP appears in archived Fresh50 comparisons. | **VERIFIED.** Neither is a current method choice in the active `run.py`; their archived scores do not establish current branch integration. |
| Trace schema | `diagnostics/trace_contract.py` defines `cwq50.trace.v1` and APIs for query, request, merge, terminal, accounting, and validation events. It can store supplied rows, provenance, completeness, and eliminations. | **PARTIAL.** It is an evidence recorder, not an executor; `record_branch_merge()` records the rows supplied by a caller and does not perform the join. |
| Runtime trace adapter | `diagnostics/i41_runtime.py` adapts pinned I41 CoR/TGAR trace hooks. It can compare method output and fake backend calls with tracing on/off. | **PARTIAL.** It is not wired into the standard CLI. Legacy query binding capture can be sampled; the adapter labels shared-variable evidence unknown/partial and branch merge evidence as candidate-lists-only. It does not recover missing rows or prove merge completeness. |
| Bounded transports | `diagnostics/bounded_runtime.py` and `request_budget.py` provide injectable request/token/time/cost limits; fixture tests patch model and SPARQL send boundaries. | **PARTIAL.** Offline guard behavior is tested, but no production provider, graph endpoint, price, or finite paired-run budget is pinned. |
| Relational executor | Synthetic trace fixtures exercise AND/OR row joins and eliminations. | **ABSENT in production.** Fixture join logic is test-only; no active executor performs typed binding joins, shared-variable intersections, or answer-type validation end to end. |

The detailed legacy evidence gaps are documented in `reports/BASELINE_01_TRACE_CONTRACT.md`: event streams may contain bounded binding samples and merged candidate IDs, but lack guaranteed complete merge input/output rows, shared join keys, per-row elimination reasons, query-to-candidate lineage, and terminal selected/emitted events. A row count/digest cannot reconstruct omitted bindings.

## 5. Offline evidence and limits

### S0 / S1 / S2 selector replay

The replay is deterministic and offline. It does not run CoR, TGAR, CFP, an LLM, or SPARQL; it applies a frozen candidate-ID gate to archived inputs. S0 preserves recorded output labels and maps only unique normalized label matches. S1 rejects unmapped or ambiguous labels and does not invent a fallback candidate. S2 would rank from candidate evidence, but the necessary verified types and per-candidate relation/binding provenance are absent.

The 5/12 value is only for this fixed 7-failure/5-control subset, not all 50 Fresh50 questions and not the new CWQ-50. S1 improves validity of one unmapped output but produces no Hits@1 gain. The archived gold-answer counterfactual that attributes a selection contribution to seven TGAR misses is a diagnostic intervention, not a deployable selector result and not proof that every gold candidate satisfied all graph constraints.

### Upstream 14

The archived logs contain 157 SPARQL history events, all marked `ok`, with no recorded timeouts/errors and `LIMIT` clauses. Two entity-search queries reached `LIMIT 1000`. A terminal filter event is recorded for 7 cases and absent for 7. The traces do not retain stable query IDs, result row IDs, complete typed binding rows, or full branch-local and post-merge candidate ID sets. Accordingly, the first disappearance cannot be located; the twelve “not observed” entries are not proof that the backend lacks those answers. Alternatives include relation/direction error, query cap or incomplete capture, candidate projection, merge loss, or upstream entity/alias mismatch. No new conclusion about causal failure is verified.

## 6. Tests, hashes, website, and operational readiness

**VERIFIED — offline tests run:**

| Suite | Command / working directory | Result |
|---|---|---|
| Phase trace/runtime/budget suite | From `research/cwq50-relational-execution/`: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -v` | 24/24 passed. Runtime tests stub OpenAI/SPARQL clients, use fake graph/model responses, and block socket connections. Logged timeout/retry lines are expected fixture behavior. |
| Fresh50 offline replay Python suite | From checkout root: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s research/cwq50-relational-execution/offline-replay/tests -p 'test_*.py' -v` | 12/12 passed; synthetic inputs, temp-directory outputs, fail-closed `--offline` checks, no network/model imports. |
| CWQ review contract Node suite | From checkout root: `node --test research/cwq50-relational-execution/web/smoke_test.mjs` | 6/6 passed. It validates the 50-row bundle and review UI contract; no prediction or trace is created. The test loads the local gold-bearing review bundle for integrity/schema checks, but did not print gold values, run inference, score new predictions, or derive tuning rules. |

**NOT TESTED:** `offline-replay/tests/ui_smoke_test.mjs` was not run because it loads `offline-replay/data/replay_view.json`, which contains gold-bearing historical cases. Browser rendering was not tested. No server was started in this audit. `reports/BASELINE_01_SITE_STATUS.md` records an earlier localhost bind denial; the browser state therefore remains unknown.

**VERIFIED — artifact integrity:** 19 of the 21 entries in `offline-replay/artifact_hashes.json` were checked and matched. The two gold-bearing entries, `data/replay_view.json` and `data/scoring_labels_gold_only.jsonl`, were intentionally skipped. The manifest had no missing non-gold files or mismatches. No frozen result was regenerated.

**Website state:** new CWQ review page is `web/index.html`, served at `http://localhost:8765/web/` when a user starts the documented local server. It presents the frozen questions, a gold-blind toggle, filters, and empty prediction/trace states; it does not display saved model predictions because none exist. Gold is in the review bundle and defaults hidden. Historic pages `web/fresh50.html` and `web/fresh50-replay.html` are separate. Serve command, documentation only: `python3 -m http.server 8765 --directory research/cwq50-relational-execution` from the dedicated checkout root. No hosted page or browser rendering was verified.

**Readiness:** offline plan/executor and trace-fixture work can proceed without Freebase or model access. Live paired CoR/TGAR execution needs a separate digest-bound, gold-free runner, frozen model/provider and scorer/config, working graph endpoint, request/token/SPARQL/time/USD caps, durable accounting, and explicit authorization. No dependencies were installed and no secret/environment values were inspected.

## 7. Evidence-backed design hypotheses

These are hypotheses to test, not root-cause findings. The active CWQ-50 has no predictions, and the historic Fresh50 evidence is incomplete.

### H1 — Preserve typed binding rows through relational joins

**Hypothesis:** a plan expressed only as relation paths and candidate IDs can lose variable assignments across branches; explicit typed binding rows and shared-variable joins would make multi-constraint execution auditable and may prevent invalid or empty merges. **Evidence:** active schema/query projection does not preserve a complete shared-variable relation; the archived upstream traces lack join inputs/outputs; current I41 adapter marks merge rows and keys absent. Synthetic tests show the trace contract can represent joins but do not prove the production methods are wrong. **Alternatives:** relation grounding/direction, incomplete query capture, backend caps, or final selection explain the observed cases. **Falsifier:** complete, uncapped runtime traces show correct bindings and joins for the failure cases, with loss arising elsewhere. **Scope:** first build a deterministic offline executor with typed variable bindings and provenance; do not claim accuracy improvement before a controlled run.

### H2 — Some “answer absent” cases may be capture/cap artifacts

**Hypothesis:** the recorded candidate lists may be incomplete evidence of actual graph retrieval; query limits or partial trace capture can make an answer look absent before the first loss is known. **Evidence:** two archived entity-search queries hit `LIMIT 1000`; terminal filter events are absent for half the upstream 14; full rows and candidate lineage are not retained. **Alternatives:** answer may truly be absent from that query, an incorrect relation/path may have been selected, or the query may have returned only intermediate entities. **Falsifier:** uncapped, completeness-proven query and branch ledgers show no target binding from the intended relation plan. **Scope:** record stable query IDs, actual caps, complete/truncated status, typed rows, and row-to-candidate/branch lineage before modifying retrieval logic.

### H3 — Final selection contributes on a narrow historic slice, but a validity gate is insufficient

**Hypothesis:** a selector that reasons over stable candidate IDs and evidence may correct some of the seven historic TGAR selection misses. **Evidence:** the historic audit reports gold IDs in final candidates for seven misses; the deterministic S1 gate rescues 0/7 and leaves six valid-but-wrong choices unchanged. **Alternatives:** candidate presence alone may reflect a semantically invalid path or an evaluation-alignment issue; the selected label may be reasonable under incomplete context. **Falsifier:** a frozen, gold-blind selector on the 7/5 fixed pools fails to meet a predeclared rescue/control criterion. **Scope:** an optional 12-case no-SPARQL selector screen; it requires a model/provider and separate finite cost approval, and cannot address the upstream 14.

## 8. Recommended next autonomous mission

**Preferred milestone:** create an offline typed relational plan and executor that consumes explicit plans and fake query responses, retains binding rows and provenance, and emits only terminal IDs justified by complete rows. Start with manually specified plans, not LLM-generated plans, to isolate execution semantics. Keep it separate from `run.py` until fixture semantics and trace contracts are stable.

**First files for a future authorized implementation task:**

1. `research/cwq50-relational-execution/relational/plan.py` — typed variables, relation atoms/direction, conjunction/disjunction, answer variable and plan validation.
2. `research/cwq50-relational-execution/relational/bindings.py` — typed binding values, stable row identity, source query/branch provenance and completeness metadata.
3. `research/cwq50-relational-execution/relational/executor.py` — injectable query adapter, deterministic joins/unions, terminal projection and fail-closed incomplete-state handling.
4. `research/cwq50-relational-execution/tests/test_relational_executor.py` — fake graph fixtures; no model or external endpoint.
5. Then, if the executor contract is sound, connect `diagnostics/trace_contract.py` to actual operator outputs and add parity tests before touching the stock CLI.

**Offline acceptance tests:**

- deterministic plan serialization/hash; reject invalid direction, unbound variable, missing answer variable, and incompatible types;
- AND joins on shared variables preserve full input/output rows and report matching keys and rejected rows; OR unions preserve arm provenance and stable deduplication;
- URI entities and literals remain typed; repeated entity IDs from distinct source rows retain distinct row provenance;
- distinguish missing query, complete empty result, truncated result, timeout, and partial rows; never label a capped result complete;
- link each terminal answer ID to its query, binding row, branch, and join path; do not emit an ID absent from the complete terminal relation;
- zero network/model/SPARQL calls, deterministic replay hashes, and gold-free inputs; verify tracing does not change fake executor output;
- keep current CoR/TGAR code and cohort manifest unchanged until a separate integration/evaluation plan is approved.

**Two alternatives:** (1) close only the I41 adapter’s missing row/merge/terminal evidence first; this is narrower but still does not supply a production relational executor. (2) run the historic 7-failure/5-control candidate-ID selector screen; this is narrower still and avoids SPARQL, but needs a model call budget and would not address the upstream 14 or prove the new architecture.

## 9. Decision and approval queue

**Can proceed autonomously in a later offline engineering task:** plan data structures, join semantics, fixture design, deterministic test boundaries, trace schema improvements, documentation, and gold-free local test runs. Keep implementation isolated from the baseline until parity and provenance pass.

**Requires a separate user decision/authorization:** which method/version to compare; model/provider and numerical request/token/time/USD ceilings; any live Freebase/NSCC/SPARQL access; whether to expose gold for scoring and when; any use of holdout/independent evaluation data; and commit/push/publication of this local branch. A new CWQ-50 result is not currently authorized by this handoff. No holdout read is proposed for the preferred offline milestone.

**UNKNOWN:** current remote branch state, live graph availability, active API credentials, exact provider pricing, and whether the professor’s meeting timing remains as previously reported. None was checked over the network or through environment values.

## 10. Smallest ChatGPT share packet

Upload this report plus the following source/docs for an architecture review. Paths are repository-relative to the dedicated checkout. Hashes are SHA-256 of the local audit bytes. Git states below describe the worktree before the sync checkpoint; subsequent commits may change them. “Untracked” means the file was not committed; it is not ignored. The historical source archives, review bundle, replay view, gold-only scoring labels, manifest question text, and other bulky/raw outputs are deliberately excluded.

| Path | Bytes | SHA-256 | Git state |
|---|---:|---|---|
| `research/cwq50-relational-execution/PROTOCOL.md` | 6,017 | `bb6bcd5bbc1f3efa85c56c2d7f5d5b08d3979f2e09656c676253fef476501897` | Untracked, not ignored |
| `research/cwq50-relational-execution/reports/BASELINE_01_DECISION.md` | 4,617 | `11be2d7c3e770e7242be58bc0beff778019cacbc075747ed0b5b9a7080239c67` | Untracked, not ignored |
| `research/cwq50-relational-execution/reports/BASELINE_01_TRACE_CONTRACT.md` | 10,144 | `49406e783d0eeab8cfd7d2a143bf68be8749eecfaa88afd0b9f6cfb5c2cb63b6` | Untracked, not ignored |
| `research/cwq50-relational-execution/diagnostics/trace_contract.py` | 17,421 | `f05c6e579c675466128c2118934f3d14d36474e027a73490564ed955ee6b2d60` | Untracked, not ignored |
| `research/cwq50-relational-execution/diagnostics/i41_runtime.py` | 9,942 | `c9e9530006409e4a265dda2252d1c3cee527174ce11f4aa7dac2b007316069d3` | Untracked, not ignored |
| `research/cwq50-relational-execution/tests/test_i41_runtime.py` | 16,509 | `2759c1316708ca7b6db70d1b6ef7e745eca063028418a70b29ccf1a9c00daa8c` | Untracked, not ignored |
| `chain_of_relations/methods/cor/agent.py` | 27,836 | `fafc004970b8bfc8109f7af3d891a58c5054f14d51b950c615999f86cf1e0b75` | Tracked, clean |
| `research/cwq50-relational-execution/offline-replay/FRESH50_SELECTOR_ABLATION.md` | 3,814 | `3af63c81e99fd009677dd819f793bc5b4738a3d042a8886fada9ad43137e61af` | Untracked, not ignored |

This report itself is the primary packet; its exact size and SHA-256 are provided in the completion message because including its own digest inside the file would change that digest. To review with ChatGPT, attach this Markdown file and only the supporting files relevant to the question. The authorized sync checkpoint publishes this report and its progress entry on the intended branch only; it does not publish the other untracked research files or alter `main`.

---

**Observed:** local source, cohort protocol, saved-result coverage, historical Fresh50 replay, and offline tests are now mapped. **Uncertain:** the live remote, browser rendering, and any external graph/model availability. **Next engineering task:** build and test the isolated fake-backend typed relational executor with binding-row provenance before integration or any paid evaluation.
