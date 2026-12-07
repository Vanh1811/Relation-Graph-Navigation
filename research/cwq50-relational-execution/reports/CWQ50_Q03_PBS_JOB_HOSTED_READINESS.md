# Q03 Readiness for PBS-Hosted Freebase

**Status: `DISCOVERY_BLOCKED`.** The one approved smoke query remains connectivity evidence only. This work made no new SPARQL, model, or Q03 request.

## Architecture established from owner-provided terminal evidence

Freebase is served by Virtuoso inside a PBS allocation. The current reported route is:

```text
Q03 process on owner Mac
  -> authenticated SSH to aspire2antu.nscc.sg
  -> local forward 127.0.0.1:18890
  -> x1002c1s4b0n0:8890/sparql
  -> GRAPH <http://freebase.com>
```

The owner reports job `26423883.pbs101`, state `R`, host `x1002c1s4b0n0`, 16 CPUs, 256 GB, and a 120-hour walltime. Earlier terminal output showed Virtuoso 07.20.3229 starting with the database under `/scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db`; its log said `HTTP server online at 8890`. The old home launcher `/home/users/ntu/anh010/freebase/run_virtuoso.pbs` and the active foreground launcher `/scratch/workshop/anh010/freebase/run_virtuoso_foreground.pbs` are distinct files. The latter's contents have not been supplied, so the actual active launch arguments and configuration still need inspection.

Keep these reported paths distinct:

| Path | Evidence in the owner transcript |
|---|---|
| `/scratch/users/ntu/anh010/freebase` | Empty `source`, `db`, and `logs` scaffold created during setup; not the observed active DB root |
| `/home/users/ntu/anh010/freebase` | Contains the older launcher, `virtuoso.py`, and a reported 52G `virtuoso_db.zip` |
| `/scratch/workshop/anh010/freebase` | Contains another reported `virtuoso_db.zip`, the active foreground launcher, extraction output, and active extracted DB directory |

No PBS script, `virtuoso.ini`, Virtuoso Python launcher, database archive, database files, or SSH `known_hosts` store exists in this checkout. Hashes and contents above are owner-transcript evidence, not locally verified files. Do not assume the home and workshop archives are identical.

The owner-provided grep output from the older home script showed `FB_ROOT=/scratch/workshop/${USER}/freebase`, `DB_ROOT=$FB_ROOT/virtuoso_extract/virtuoso_db`, and a launch of `virtuoso.py start 8890 -d "$DB_ROOT"`. That indicates Virtuoso is pointed at an extracted database directory; it does **not** establish which archive produced those bytes or how/when the named graph was loaded. The active `run_virtuoso_foreground.pbs` body and safe `virtuoso.ini` keys were not supplied, so startup/config parity between the old and active scripts remains unverified. The reported log line `HTTP server online at 8890` plus the previously approved one-triple query show service readiness/connectivity, not snapshot provenance or endpoint completeness.

## Runtime binding and stop behavior

The discovery-only CLI now uses the pinned remote endpoint directly through its own managed OpenSSH tunnel. It does not attach to an unrelated tunnel or assume that another task process can reach the Mac's `localhost`. SSH authentication remains interactive password/keyboard-interactive; the code does not store the password. Strict host-key checking, a separately pinned `known_hosts` file, loopback-only bind, one exact remote host/port/path, no redirects, and no hidden retries remain required.

Before **each** of the four SPARQL discovery attempts, the managed tunnel asks the authenticated login node for `qstat -f <job-id>`. It records only allowlisted PBS fields plus a hash of raw `qstat` output. If the job is no longer `R`, its job ID or compute host differs, or the tunnel pin changes, the reserved attempt is consumed and the SPARQL request is not sent. A new job/host requires a new config, run ID, policy hash, dataset manifest, and approval.

The four generated queries are directional candidate discovery for the two frozen Q03 topic entities, scoped to `GRAPH <http://freebase.com>`, each with `LIMIT 100`. The orchestration layer independently enforces at most four physical attempts, zero retries, exactly 100 response rows, at most 1 MB response bytes and 262,144 query bytes, 30 seconds per request and 300 seconds total. It is sequential (concurrency one). Reaching 100 rows or transport-level body truncation stops discovery immediately and records the unattempted directions; that capture is marked incomplete and cannot ground a plan. Fewer than 100 rows do not establish that the graph is complete. The CLI emits candidates and provenance only; it does not select a semantic relation, construct a real-grounded plan, run either execution arm, or score answers.

### Trust-provider interface

Because no trust key or project approval-verification mechanism was supplied, the code does not manufacture one. The final config pins an owner-reviewed provider module hash and an independently verified trust-root file hash. The separately signed approval bundle is passed to `discover` as a command argument so its digest is not embedded in the config whose hash the bundle must sign. The provider module must implement `create_q03_discovery_trust_context(approval_bundle, trust_root_bytes, run_context)` and return typed `StageAuthorization` and `LiveDispatchApproval` instances plus independent dispatch, stage-authorization and discovery-capture verifier callables. It must cryptographically verify the signed bundle against the exact Q03 run ID, config/policy hashes, endpoint, previous checkpoint and four-attempt cap. A boolean field in JSON is never sufficient. The current repo contains only this fail-closed interface; there is no provisioned provider/root or signed approval.

## Dataset and snapshot provenance

The reported archive path, extracted `virtuoso.db`, `virtuoso.ini`, transient database files, extraction log, active launcher, and Python script have not been checksummed. No upstream Freebase release ID/checksum, endpoint completeness guarantee, or consistency guarantee is present in the repository. A file manifest hash identifies the files observed; it does not authenticate Freebase's original upstream release or prove the live endpoint is an atomic snapshot.

`evaluation/build_nscc_virtuoso_manifest.py` creates a create-only JSON manifest from the actual paths and SHA-256 hashes. It is read-only with respect to Virtuoso inputs, requires a matching `PBS_JOBID` and compute hostname, includes the exact active launcher/script/config/extraction-log paths, and requires `--accept-live-non-atomic` to hash a running database as non-atomic. This script hashes large files, including the archive and DB files. Do not run it on a login node; arrange the read inside an allocated compute job and account for I/O. The CLI rejects `metadata_only` manifests and refuses local-manifest snapshot identity unless the owner explicitly accepts the consistency limitation.

The current config must ultimately distinguish either:

1. **Verified upstream release:** supply the release identity, checksum and independent source reference, plus evidence that the active DB was extracted/loaded from that source; or
2. **Local database fingerprint:** use the canonical dataset-manifest digest, explicitly label it as a local fingerprint, and accept that a live file hash is non-atomic and not an upstream release checksum.

## NSCC allocation and cost boundary

The owner-provided `qstat` transcript reports 16 CPUs, 256 GB, 120 hours requested, and 05:06:43 used for job `26423883.pbs101`. The `myprojects` output as of 2026-12-07 20:07:40 +08:00 reports a CPU-hour rate of 1 SU, project grant 100,000 SU, `Used=7,947.764`, `Balance=90,132.236`, and `In Doubt=1,920.000`. The requested job allocation therefore has a maximum CPU reservation of **16 × 120 × 1 = 1,920 SU**, numerically matching the project `In Doubt` value. The report does not itself attribute that project-wide `In Doubt` amount to a particular job. A separate “Overall CPU usage” line reports 7,948.640 SU, **0.876 SU higher** than the summary `Used`; preserve that discrepancy and ask NSCC if it affects accounting.

The 1,920 SU is the whole existing job reservation, not a per-query tariff or a zero-cost claim. The pilot proposes to reuse that running job and submit no new PBS allocation. The 300-second client window corresponds to at most **16 × 300 / 3,600 = 1.333 allocated CPU-hours/SU** if all 16 CPUs are counted for that slice; this is only a conditional allocation-time comparison, not an incremental bill or a value that can be apportioned across four requests. No USD/SGD conversion or per-SPARQL charge is established. The exact PBS and quota transcript was supplied in chat but is not yet saved as an owner-controlled evidence file with a verified hash, so the template remains blocked.

The production transport now supports `pbs_job_allocation_su` accounting. It pins the PBS job allocation evidence and records the same SU ceiling and quota-evidence hash in each write-ahead ledger reservation and capture manifest; USD cost fields remain `null`/unknown, never zero. It does not submit or extend jobs, debit SU per query, or prove a financial charge. At dispatch it rechecks the exact job/host/CPU/memory/walltime and requires at least the 300-second policy window to remain. Owner approval must explicitly limit this run to the already allocated job and its existing 1,920 SU ceiling. If the service must be requeued, extended, or moved to a new job, stop and obtain a new resource approval.

Sources: [ASPIRE 2A FAQ: compute-node access and SU accounting](https://help.nscc.sg/aspire2a/faqs/), [NSCC SRAP pricing](https://www.nscc.sg/srapolicy/). The owner's `qsub` output is the evidence for this job's 16 CPU / 120-hour request; the official FAQ supplies the general SU accounting rule.

## SSH route policy

NSCC's FAQ documents SSH to a running compute node only through a login node, after exporting the relevant `PBS_JOBID`; that SSH session is tied to the job and ends with it. The owner reports that the compute-node listener is `0.0.0.0:8890`, and the earlier Mac tunnel reached the endpoint. These observations do **not** establish NSCC permission for login-node TCP forwarding or exposure of that listener on the compute network. Obtain confirmation for the exact route and listener before dispatch. The compute-node ECDSA key was automatically accepted into `known_hosts` by SSH (trust-on-first-use); it is not an independently verified pin. Do not replace strict host-key checks or use an unverified `ssh-keyscan` result as a trust pin.

NSCC announced on 25 June 2026 that SSH key authentication was disabled and password authentication is required. The implementation explicitly disables public-key authentication and prompts interactively.

Sources: [ASPIRE 2A FAQ: compute-node SSH via login nodes](https://help.nscc.sg/aspire2a/faqs/), [NSCC SSH authentication notice (25 June 2026)](https://help.nscc.sg/aspire2aplus/immediate-action-required-change-to-ssh-access-method-for-aspire-2a-and-aspire-2a-system/).

## Owner checks — no SPARQL

### 1. Recheck the current PBS allocation on the login node

```sh
JOB_ID=26423883.pbs101
qstat -f "$JOB_ID" | awk -F ' = ' '
/^Job Id:/ || /job_state =/ || /exec_host =/ || /Resource_List.select =/ || /Resource_List.walltime =/ || /resources_used.walltime =/ { print }
'
```

Require `job_state = R`, one compute host `x1002c1s4b0n0`, 16 CPUs, 256 GB, and `120:00:00` walltime. The owner transcript reports `resources_used.walltime = 05:06:43`; recheck immediately before any approved dispatch. The qstat output in the transcript has no captured observation timestamp/hash. The separate `myprojects` output is timestamped 2026-12-07 20:07:40 +08:00 and reports the figures above; save a fresh sanitized extract and hash it. Do not use the failed `myquota -p personal-anh010` result as project quota evidence.

To create a private, sanitized owner evidence bundle (no SPARQL; the `myprojects` filter excludes the registration email), run on the NSCC login node:

```sh
umask 077
JOB_ID=26423883.pbs101
EVIDENCE_DIR="$HOME/q03-owner-evidence-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 "$EVIDENCE_DIR"
date -u +'%Y-%m-%dT%H:%M:%SZ' > "$EVIDENCE_DIR/observed_at_utc.txt"
qstat -f "$JOB_ID" | awk -F ' = ' '
/^Job Id:/ || /job_state =/ || /exec_host =/ || /Resource_List.select =/ || /Resource_List.walltime =/ || /resources_used.walltime =/ { print }
' > "$EVIDENCE_DIR/qstat-route.txt"
myprojects | awk '
/^\| Past 30 days/ || /^\| Overall/ || /^Summary of Project personal-anh010 as of/ || /^\| SU[[:space:]]*\|/ || /^In doubt - SU/ || /^\| CPU Hour/ { print }
' > "$EVIDENCE_DIR/project-resource-summary.txt"
chmod 600 "$EVIDENCE_DIR"/*.txt
sha256sum "$EVIDENCE_DIR"/*.txt
printf 'Evidence directory: %s\n' "$EVIDENCE_DIR"
```

Review the sanitized contents and hashes locally. `myprojects` still reports project totals, not a per-SPARQL cost; preserve the `Used`/`Overall CPU usage` discrepancy rather than choosing one. The live runner must receive a reviewed evidence file and matching SHA-256 before dispatch.

After independently pinning the login host key (do not trust the compute-node key that SSH auto-added), copy the two small text files to the Mac through the verified login host. Set `EVIDENCE_DIR` to the path printed by the NSCC command, and use the known-hosts file reviewed for the login host:

```sh
# Run on the Mac after the NSCC command has completed.
KNOWN_HOSTS="$HOME/.ssh/known_hosts_nscc_q03"
LOCAL_EVIDENCE_DIR="$HOME/q03-owner-evidence-$(date -u +%Y%m%dT%H%M%SZ)"
printf 'Paste the exact EVIDENCE_DIR path printed by NSCC: '
IFS= read -r EVIDENCE_DIR
mkdir -m 700 "$LOCAL_EVIDENCE_DIR"
scp -F /dev/null \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  -o GlobalKnownHostsFile=/dev/null \
  -o UpdateHostKeys=no \
  "anh010@aspire2antu.nscc.sg:$EVIDENCE_DIR/qstat-route.txt" \
  "anh010@aspire2antu.nscc.sg:$EVIDENCE_DIR/project-resource-summary.txt" \
  "$LOCAL_EVIDENCE_DIR/"
shasum -a 256 "$LOCAL_EVIDENCE_DIR"/*.txt
```

Use the local absolute path and matching hash of `project-resource-summary.txt` for `pbs_allocation_budget.evidence_ref` / `evidence_sha256` and `freebase.quota_evidence_ref`. Record the qstat file's local path/hash in the owner evidence package and `scheduler_observation.qstat_evidence_sha256`. These hashes provide integrity checks; the independent approval verifier must still review the source and bind the resource values to the run.

### 2. Confirm the job-to-host route through NSCC's documented login-node path

On the login node:

```sh
export PBS_JOBID=26423883.pbs101
ssh x1002c1s4b0n0
```

At the compute-node prompt, run only local checks:

```sh
hostname -s
printf 'PBS_JOBID=%s\n' "$PBS_JOBID"
ss -ltn | awk '$4 ~ /:8890$/ { print }'
pgrep -x virtuoso-t
grep -F 'HTTP server online at 8890' /scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db/virtuoso.log | tail -n 1
```

No `curl` or SPARQL request is part of this check. Stop if host, job ID, process, or port differs. Inspect only the active foreground script and the old home copy separately; do not assume they match:

```sh
grep -nE '^#PBS|FB_ROOT|DB_ROOT|virtuoso.py start' \
  /scratch/workshop/anh010/freebase/run_virtuoso_foreground.pbs \
  "$HOME/freebase/run_virtuoso.pbs" \
  | grep -viE 'password|passwd|secret|token'
```

Inspect safe configuration keys without dumping the whole INI file:

```sh
awk -F= '/^[[:space:]]*(ServerPort|HTTPServerPort|ServerThreads|DirsAllowed|DatabaseFile|ErrorLogFile|TransactionFile|LockFile|TempDatabase)[[:space:]]*=/ { print }' \
  /scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db/virtuoso.ini
```

### 3. Pin the login host key on the Mac

Use a dedicated `known_hosts` file and a fingerprint obtained from an independently trusted NSCC channel. Do not establish trust with a first-contact scan. Then verify and record:

```sh
KNOWN_HOSTS="$HOME/.ssh/known_hosts_nscc_q03"
ssh-keygen -F aspire2antu.nscc.sg -f "$KNOWN_HOSTS"
ssh-keygen -lf "$KNOWN_HOSTS"
shasum -a 256 "$KNOWN_HOSTS"
```

The same verified file and digest must be placed in the final Q03 config. Keep the SSH password out of shell history, config, process arguments, ledger and response captures.

### 4. Build a dataset manifest only on the allocated compute node

First copy the reviewed script from the Mac checkout to an owner-controlled scratch tools directory, using the already verified login-host key. Example after `KNOWN_HOSTS` has been verified:

```sh
scp -F /dev/null \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  -o GlobalKnownHostsFile=/dev/null \
  -o UpdateHostKeys=no \
  research/cwq50-relational-execution/evaluation/build_nscc_virtuoso_manifest.py \
  anh010@aspire2antu.nscc.sg:/scratch/users/ntu/anh010/build_nscc_virtuoso_manifest.py
```

Only after deciding that hashing the active files' I/O and the non-atomic limitation are acceptable, run this on the allocated compute host. It hashes the full source archive and each listed DB file; it does not stop or restart Virtuoso:

```sh
FB_ROOT=/scratch/workshop/anh010/freebase
DB_ROOT="$FB_ROOT/virtuoso_extract/virtuoso_db"
mkdir -p -m 700 /scratch/users/ntu/anh010/q03-provenance
python3 /scratch/users/ntu/anh010/build_nscc_virtuoso_manifest.py \
  --job-id 26423883.pbs101 \
  --compute-host x1002c1s4b0n0 \
  --graph-iri http://freebase.com \
  --db-root "$DB_ROOT" \
  --source-archive "$FB_ROOT/virtuoso_db.zip" \
  --launcher "$FB_ROOT/run_virtuoso_foreground.pbs" \
  --virtuoso-script "$HOME/freebase/virtuoso.py" \
  --virtuoso-config "$DB_ROOT/virtuoso.ini" \
  --extraction-log "$FB_ROOT/extract.log" \
  --virtuoso-version '07.20.3229-pthreads for Linux as of Aug 15 2018' \
  --database-file "$DB_ROOT/virtuoso.db" \
  --database-file "$DB_ROOT/virtuoso.ini" \
  --database-file "$DB_ROOT/virtuoso.log" \
  --database-file "$DB_ROOT/virtuoso.lck" \
  --database-file "$DB_ROOT/virtuoso.pxa" \
  --database-file "$DB_ROOT/virtuoso-temp.db" \
  --database-file "$DB_ROOT/virtuoso.trx" \
  --consistency live_non_atomic_hash \
  --accept-live-non-atomic \
  --out /scratch/users/ntu/anh010/q03-provenance/virtuoso-manifest-26423883.json
```

The output parent must already exist and not be world-writable; create it only after reviewing its storage location. The `--accept-live-non-atomic` flag is an explicit owner acceptance, not an automatic conclusion. If that limitation is not acceptable, do not run this command against the live database; obtain a consistent/quiescent copy and hash that copy in an allocated job. The manifest is not an official Freebase release checksum.

After recording the generator's `manifest_file_sha256`, retrieve only this small manifest to the Mac using the same verified host key (create a fresh destination directory so no existing artifact is overwritten):

```sh
LOCAL_PROVENANCE_DIR="$HOME/q03-provenance-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 "$LOCAL_PROVENANCE_DIR"
scp -F /dev/null \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  -o GlobalKnownHostsFile=/dev/null \
  -o UpdateHostKeys=no \
  anh010@aspire2antu.nscc.sg:/scratch/users/ntu/anh010/q03-provenance/virtuoso-manifest-26423883.json \
  "$LOCAL_PROVENANCE_DIR/virtuoso-manifest-26423883.json"
shasum -a 256 "$LOCAL_PROVENANCE_DIR/virtuoso-manifest-26423883.json"
```

## Commands available in the research checkout

From `research/cwq50-relational-execution/`, the dry-run command makes no SSH, scheduler, model, or SPARQL request and refuses to claim readiness:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator dry-run \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl
```

After all owner evidence is supplied, create a separate final config and manifest path. The following policy command is also offline; run it after pinning the exact policy fields to compute the policy SHA and final deterministic run ID:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator policy-preview \
  --config reports/CWQ50_Q03_PILOT_CONFIG.owner.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --dataset-manifest "$LOCAL_PROVENANCE_DIR/virtuoso-manifest-26423883.json"
```

First copy the returned policy hash into the final config, then rerun `policy-preview`; only a `POLICY_PINNED` result supplies the final run ID. Initialize the local journal with that exact config and run ID, then obtain a separate signed approval bundle bound to its checkpoint hash:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator init \
  --config reports/CWQ50_Q03_PILOT_CONFIG.owner.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --run-dir /absolute/path/to/q03-run-directory \
  --run-id '<run-id-from-final-policy-preview>'
```

The live discovery command is implemented but is intentionally not runnable with the current template. **Do not run it until the final policy hash, run ID, trust provider/root, dataset evidence, approved cost envelope, forwarding permission, and separate discovery authorization have all been verified.** The command, once approved, is:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator discover \
  --config reports/CWQ50_Q03_PILOT_CONFIG.owner.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --dataset-manifest "$LOCAL_PROVENANCE_DIR/virtuoso-manifest-26423883.json" \
  --run-dir /absolute/path/to/q03-run-directory \
  --run-id '<run-id-from-policy-preview>' \
  --approval-bundle /absolute/path/to/signed-q03-discovery-approval.json
```

The live command opens its own strict pinned tunnel and prompts for SSH authentication. It does not depend on the manually open tunnel at `127.0.0.1:18890` and sends only the four approved discovery queries. There is no execution, plan selection, model call, or scoring command in this milestone.

## Remaining gates before a discovery-only approval

1. Fresh `qstat` route check immediately before dispatch; the CLI repeats it before every SPARQL request.
2. Actual active foreground launcher and `virtuoso.ini` evidence; source/archive/database file hashes and a manifest generated on the allocated compute node.
3. An upstream snapshot reference/checksum, or explicit acceptance of the local-manifest/non-atomic limitation; verify the endpoint was loaded from that source.
4. Evidence that the named graph is complete enough for candidate discovery; the one-row smoke test is insufficient.
5. Dedicated login-host known-hosts pin/authentication source and NSCC confirmation that local TCP forwarding to the compute-node HTTP port is allowed.
6. Save and hash current `qstat`/`myprojects` evidence; obtain explicit owner approval to use only the already running 16-CPU/120-hour job (maximum 1,920 SU allocation), with no requeue, extension, or replacement job. The 300-second request window is not a per-query cost. Keep the 0.876 SU usage discrepancy visible.
7. The runner now has a PBS/SU accounting mode. It stores the job-level cap and quota evidence hash in the policy, durable request ledger, and response manifest; USD fields remain unknown. This is an accounting bound, not a zero-cost assertion or a per-query SU debit. Obtain NSCC clarification if any monetary charge applies outside the SU allocation.
8. Owner-controlled durable ledger/capture directories with reviewed permissions and retention.
9. Independently trusted verifier provider and trust-root fingerprint. The adapter must validate the signed approval bundle against the exact run/config/policy/endpoint/previous-checkpoint/4-attempt scope and verify the captured evidence; JSON booleans or hashes alone are not authorization.
10. An owner-selected approval reference, final policy hash, final run ID, and separate explicit approval for exactly Q03 discovery. It must not authorize semantic selection or relational execution.

## Professor-facing status

Demonstrated: the architecture can host the KG inside PBS, bind query capture to the job-specific compute host and graph, revalidate the job over the authenticated SSH route before each physical attempt, and fail closed on job rollover. The one prior smoke query confirms connectivity only.

Not demonstrated: a provenance-verified dataset snapshot, real relation candidates from Q03, semantic relation choice, a grounded Q03 plan, or answer accuracy. The next useful evidence is the real dataset manifest and approved four-query discovery capture—not another synthetic score.
