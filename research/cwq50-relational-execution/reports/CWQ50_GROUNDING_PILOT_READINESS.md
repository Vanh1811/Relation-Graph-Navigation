# CWQ-50 Relation-Grounding Pilot Readiness

**Status: `PARTIALLY_READY`.** The offline relation-evidence interface and typed comparison executor are implemented and mock-tested. The real frozen cohort still has **0 grounded plans**, so this report does not authorize or claim a live pilot.

**2026-12-07 connectivity addendum:** The owner reported a successful single-row, read-only smoke query from the Mac through an authenticated SSH tunnel to the then-active job endpoint. This establishes connectivity only; it does not add a Q03 relation candidate, snapshot identity, semantic selection, or accuracy evidence. See [`CWQ50_SINGLE_QUESTION_PILOT_GATE.md`](CWQ50_SINGLE_QUESTION_PILOT_GATE.md) for the exact route, transport safeguards, and remaining blockers. The one-query approval is complete; further SPARQL requests require separate approval.

**2026-12-07 PBS allocation addendum:** The owner reports job `26423883.pbs101` running on `x1002c1s4b0n0` with 16 CPUs, 256 GB, 120 hours requested, and 05:06:43 used. `myprojects` reports 1,920 SU In Doubt and 90,132.236 SU Balance as of 20:07:40 +08:00; its Overall CPU usage differs from summary Used by 0.876 SU. The Q03 discovery transport now binds the existing job's 1,920 SU allocation without inventing a per-query price or zero-cost claim. The transcript still needs a saved, reviewed, hash-pinned evidence file. The discovery CLI remains blocked by dataset provenance, forwarding/host-key trust, verifier roots, and separate approval. See [`CWQ50_Q03_PBS_JOB_HOSTED_READINESS.md`](CWQ50_Q03_PBS_JOB_HOSTED_READINESS.md).

This report records the earlier three-question proposal. The first pilot is now Q03 only; use [`CWQ50_SINGLE_QUESTION_PILOT_GATE.md`](CWQ50_SINGLE_QUESTION_PILOT_GATE.md) and [`CWQ50_Q03_PILOT_CONFIG.template.json`](CWQ50_Q03_PILOT_CONFIG.template.json). The previous 144-attempt proposal is superseded and is not authorization.

## Frozen inputs and evidence boundary

- Frozen CWQ-50 manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`.
- Gold-free 50-question projection SHA-256: `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`.
- Cohort order, question IDs, gold answers, and labels are unchanged. Plan generation reads only the projection fields: schema, question ID, question text, and topic entity IDs.
- No gold answers, reference SPARQL, evaluation labels, predictions, or holdouts are used by relation discovery, plan building, structural coverage, or the pilot selection.

## Relation-grounding integration

`evaluation/relation_grounding.py` defines a versioned discovery artifact and offline replay interface. Each directional query record retains the exact query text and normalized UTF-8 JSON response bytes, their SHA-256 values, question/topic/path context, direction, status, row completeness/counts, physical attempt count, candidate predicate IDs, and KG snapshot ID/hash. Selection evidence binds the discovery inputs, selector/config, selected predicate/direction/rank list, optional selector response hash, and output hash.

Before the gold-free builder runs, the verifier checks the exact question/input/topic hashes; query and response bytes against their hashes; candidate IDs against values in the captured JSON; complete head and tail evidence for every topic; a consistent snapshot; selection membership in the matching query and direction; and every plan atom against the selected predicate/direction set. Missing or inconsistent evidence returns `UNGROUNDED`; an exception in the builder returns `BUILD_FAILED`. Mock evidence returns `MOCK_GROUNDED`, never `GROUNDED`.

These are integrity and consistency checks, not endpoint authentication. Hashes alone cannot prove who served a response or that a claimed snapshot is genuine. A real run must preserve endpoint identity and a verifiable snapshot reference, keep the captured evidence, and pin the capture/parser code. No real discovery artifacts have been recovered or generated here, and no reviewed deterministic semantic selector/builder is available; every frozen question remains `relation_grounding=unavailable`, `plan_status=not_generated`.

## Structural operator coverage

The typed `Compare` node now supports `<`, `<=`, `=`, `!=`, `>=`, and `>` on XML Schema integer/decimal literals, timezone-free `xsd:date`, and positive four-digit `xsd:gYear`. Numeric comparisons use exact decimal arithmetic; incompatible datatype families, language literals, malformed values, or unsupported datatypes fail closed. The executor preserves source rows and provenance, and suppresses answers when its input is incomplete.

| Audit point | Structurally representable | Unsupported | Uncertain | Grounded plans |
|---|---:|---:|---:|---:|
| Prior schema | 14 | 32 | 4 | 0 |
| With typed comparisons | 31 | 15 | 4 | 0 |

The 17-question increase is 9 numeric comparisons and 8 date comparisons. The remaining unsupported labels are 7 temporal superlatives, 5 maximum selections, 2 minimum selections, and 1 temporal interval overlap. These counts describe operator shape only. They do not establish relation IDs, direction, a correct plan, or answer accuracy.

The executor still does not implement `COUNT`, aggregation, top-k/`ORDER BY`, argmin/argmax superlatives, negation, interval overlap, `xsd:dateTime`, timezone-bearing dates, or floating-point numeric datatypes. The comparison extension does not rewrite any of those operators into conjunctions.

## Gold-free pilot cohort

The proposed pilot has three frozen questions chosen by their visible structural category. Their IDs and topic IDs below come from the verified gold-free projection:

| Frozen ordinal | Question ID | Topic IDs | Pilot role |
|---:|---|---|---|
| 03 | `WebQTrn-1659_920387fd69ba8ecf8b37f30c53a296c5` | `m.07c1_2`, `m.052tn3j` | Shared-variable, multi-anchor conjunction. |
| 01 | `WebQTrn-3249_603f103eff0d5a9cdc1709f9b5a402e7` | `m.075kfb` | Numeric comparison. |
| 09 | `WebQTrn-423_ce9f01df27adbfc73deaa6a14e5aa69c` | `m.020bkmh` | Date comparison. |

For each question, the future run must capture relation candidates in both directions, produce and review a plan whose every predicate/direction is supported by that evidence, then pin the plan hash. The per-atom control and conjunction-pushdown treatment must consume the exact same plan bytes and hash. Require complete execution, equal typed answer sets, valid per-arm provenance, and reconciled physical-attempt ledgers before accepting a pair. CoR and TGAR remain separate reference baselines; this execution-only pilot does not replace or score them.

## Proposed limits and approval draft

These are finite proposed ceilings, not active permissions:

| Budget | Proposed ceiling | Notes |
|---|---:|---|
| Questions | 3 | Only the IDs listed above. |
| Relation-discovery physical SPARQL attempts | 24 | At most 12 logical discovery queries and one retry per query; retries count toward the cap. This allows the 8 initial topic/direction queries plus at most 4 continuation queries. |
| Per-atom control attempts | 60 | At most 20 per question, including retries. |
| Conjunction treatment attempts | 60 | At most 20 per question, including retries. |
| Total physical SPARQL attempts | 144 | Discovery + control + treatment; all retries count. |
| Retry ceiling | 1 per logical query | No hidden transport retries. |
| Request timeout | 30 seconds | Proposed. |
| Total wall time | 1,800 seconds | Proposed, including discovery, execution, and artifact validation. |
| Concurrency | 1 | Proposed to make accounting and stop behavior easier to audit. |
| Paid model requests / tokens | 0 / 0 | Proposed pilot uses pinned local plan-building code. If a model is required, stop and prepare a separate bounded model request; model/provider/token values are otherwise `UNKNOWN`. |
| Maximum endpoint spend | `UNKNOWN` | Endpoint pricing/quota is not established; this blocks approval and execution. |

**Still `UNKNOWN` or missing:** active dataset/source provenance and graph completeness; independently verified compute/login host-key evidence; NSCC permission for the SSH forwarding route; credential-source reference; saved/hash-pinned PBS quota evidence; authenticated capture, selection, and authorization trust roots; durable evidence paths; owner approval; and a reviewed semantic selector. The Q03 production transport supports the exact endpoint through a managed SSH tunnel, bounded timeouts, no redirects/hidden retries, durable pre-dispatch ledgers, response capture, and PBS/SU job-allocation accounting. The discovery CLI exists but remains blocked; it does not make calls without the trusted gates. Any semantic model request would require separate approval.

### Prepared approval request (not submitted)

> Superseded historical wording; this is not an active approval request. The three-question/144-attempt proposal has been replaced by the Q03-only gate in `CWQ50_SINGLE_QUESTION_PILOT_GATE.md`.

The Q03 discovery command is implemented but cannot run with the current template: its dataset, route-trust, quota-evidence, verifier, and authorization inputs remain incomplete. The safe preflight command in `CWQ50_SINGLE_QUESTION_PILOT_GATE.md` never contacts the network. Do not substitute the mock runner for a live run.

## Reproducible offline commands

Run from `research/cwq50-relational-execution/`:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest \
  tests.test_relation_grounding \
  tests.test_relational_comparison \
  tests.test_cwq50_operator_coverage -v

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover \
  -s tests -p 'test_[!i]*.py' -q

node --test web/*_smoke_test.mjs
```

The full Python discovery command excludes only the existing I41 runtime test whose archived `chain_of_relations` package is not present in this checkout. Synthetic relation artifacts and graph fixtures are explicitly mock-only and are not CWQ scores.

## Professor-facing explanation

We have extended the typed executor to run exact numeric and date comparisons and connected relation discovery to a gold-free plan builder through evidence that can be saved and replayed. In the frozen CWQ-50 audit, this makes 17 more question shapes expressible: 31 of 50 are structurally representable, while 15 still need superlative or interval operators. This is not a claim that any plan is correct: there are still zero grounded real plans, no CWQ accuracy result, and no comparison against CoR or TGAR. The next evidence gate is a separately approved, budgeted relation-discovery pilot against a pinned Freebase snapshot.
