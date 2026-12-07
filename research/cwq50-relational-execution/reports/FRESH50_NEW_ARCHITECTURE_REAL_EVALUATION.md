# Fresh50 Real Evaluation — Archive and Pilot Gate

**Status: `BLOCKED_BEFORE_PILOT` (2026-12-08).** No Fresh50 inference or SPARQL request was run in this work. The attached task requires a separate approval bound to the exact pilot before any live model or KG request; that approval has not been given.

## Cohort and historical baseline evidence

The local report `FRESH50_ARCHIVED_ANALYSIS.md` describes `fresh50_strong_branch_cor_vs_v113_vs_p256` as a 50-question development cohort with 25 CWQ and 25 GrailQA questions, 150 method/question runs, and reports CoR 25/50, TGAR v1.1.3 29/50, and CFP 27/50. These are **existing report claims**, not independently reverified in this workspace during this turn. The report's referenced `data/fresh50_archive_bundle.json` is absent; the accessible `data/` directory contains only the frozen CWQ gold-free plan input.

The accessible offline replay manifest is not the full benchmark. `offline-replay/FRESH50_CASE_MANIFEST.csv` has 26 records: 7 selector failures, 5 both-correct controls, and 14 upstream misses (16 CWQ and 10 GrailQA). These cases were selected for diagnosis using historical outcomes. They cannot be used to choose the requested gold-blind pilot. `FRESH50_OFFLINE_REPLAY_RESULTS.csv` has 36 arm rows for those 12 selector/control cases; it is not a complete CoR/TGAR prediction set for the 50-question cohort.

`FRESH50_INPUT_INVENTORY.csv` records source hashes for the original frozen manifest (`6f0d0879272b4789184af3fb8ce113bef518ff33a46dde5f2193e56a140eec37`), canonical metrics (`0661a2520a0c4d3e23c645508a2fecb59355413f056cd470d3f1a34897a517dc`), and official runs (`f9381138a3079bb05eb8931ca5f58a3f4107e20ef8046bc2e14b3d9685f7e72f`). Those are inventory-recorded hashes; the source files could not be read here to verify them. The inventory does not provide original model/provider and prompt configuration files or the historical scorer implementation/configuration.

| Required artifact | Current evidence | State |
|---|---|---|
| Exact ordered 25 CWQ + 25 GrailQA manifest | Only the source path and hash are recorded in the inventory; original file inaccessible | Missing for verification |
| Gold-free question text and topic entities for all 50 | Not present as a full-cohort projection in the accessible workspace | Missing |
| Original CoR and TGAR predictions/runs | Inventory has recorded source hashes; original `runs.jsonl` inaccessible | Missing for verification |
| Original model/provider and prompt configurations | Not present in the accessible replay inventory | Missing |
| Historical scorer and its compatibility evidence | Current CWQ ID scorer and offline replay scorer are available, but historical Fresh50 compatibility is unproven | Missing |

## Execution integration audit

- `integrations/cor_relational.py` compiles an already-selected CoR relation path and constraints into a typed relational plan. It does not run CoR relation discovery, call the original reasoner, or produce model-selected plans by itself.
- `evaluation/cwq50_runner.py` explicitly accepts only an `offline_mock_only` SPARQL service and labels outputs `cwq50_synthetic_mock`. It is not a live Fresh50 runner.
- The accessible Python evaluation/integration tree contains no production model-provider client. The Q03 live CLI is discovery-only, uses a job-specific config, and is not a Fresh50 inference orchestrator.
- Therefore the current code cannot yet run the requested end-to-end CoR/TGAR/new-method comparison. The actual CoR source flow and original provider configuration must be available before a real integration or request budget can be specified.

## Freebase evidence and timeout

The owner reports that the self-hosted Virtuoso instance is running for PBS job `26423883.pbs101` on `x1002c1s4b0n0`, graph `http://freebase.com`, with the Mac tunnel at `http://127.0.0.1:18890/sparql`. An earlier separately approved one-row query established connectivity only. The owner also reports that a broad mascot/team join timed out after 30 seconds. Preserve that as an owner-reported timeout; its exact query text, query hash, timestamp, and physical-request ledger are not available here. Do not repeat that query unchanged.

The job and endpoint are time-bound. Revalidate the PBS allocation, active host, SSH host-key pin, and forwarding policy immediately before any separately approved request. No request can be routed through the task's isolated environment by assuming it shares the Mac's localhost tunnel.

## Pilot gate

No exact pilot request is issued yet. The required question IDs cannot be selected without the original full manifest and gold-free inputs. The method list, model/provider, prompt settings, question-level request counts, token bounds, and physical SPARQL attempt bound also cannot be calculated without the original inference configuration and end-to-end CoR flow. Inventing those values would make an approval request non-auditable.

The smallest next owner action is to attach the legacy checkout `/Users/vietanh/Desktop/fyp/Chain-of-Relations` to this chat as a read-only worktree, or provide an accessible read-only archive containing the frozen 50-question manifest, gold-free question/topic inputs, baseline run records, model/prompt configs, scorer, and the original CoR inference source. Direct filesystem listing and Codex worktree attachment attempts both failed with `Operation not permitted`; the legacy checkout was not modified.

After access is restored, the next offline steps are to hash and validate the exact ordered 25+25 cohort; verify historical predictions and scorer provenance; inspect the actual CoR path from question input through relation discovery, model selection, SPARQL and output scoring; select a small pilot by gold-free structural criteria; and calculate enforceable request/token/time/spend caps. Only then present a concise approval request naming exact question IDs, methods, endpoints, budgets, evidence paths, and stop conditions. Do not dispatch until that exact request is separately approved.

## Website and result reporting

No website result was changed because this turn produced no new real benchmark result. Do not relabel synthetic demonstrations or the 12-case offline selector replay as Fresh50 model/KG inference. Once approved real runs complete, store raw captures outside Git and publish only sanitized manifests, checksums, per-question outcomes, and complete failure/timeout counts.

## Evidence and limits

- Accessible cohort manifest SHA-256: `0e6298e5bddeb5b6f210cae1e91ee944d39aa0c2dee59c8b0ac1b02acf768ac0` (26 diagnostic cases, not the original 50).
- Accessible input inventory SHA-256: `23ebf2742ff3c6caefc8abf6fe2d17bdf8bd0e1f33b66465c62b6825d6f74625`.
- Accessible offline replay result SHA-256: `c503d7207253ae126899138f5d69d83c52ce4dbfb47a0e82f77204794cf84c4a` (36 rows, selector/control replay only).
- No live model, SPARQL, or Freebase request was made. No pilot question was selected and no plan was generated from gold. No sealed holdout was accessed.
