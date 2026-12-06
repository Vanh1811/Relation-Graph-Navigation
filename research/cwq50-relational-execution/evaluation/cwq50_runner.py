"""Offline-only paired runner for pinned typed CWQ-50 plans.

The runner constructs the production SPARQL renderer/parser around an injected
service explicitly marked as a mock. It has no HTTP client or live transport.
Gold-bearing manifest columns are never passed to plan generation or execution.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import time
from typing import Any, Mapping, Protocol, Sequence

from diagnostics.request_budget import BudgetExceeded, RequestBudget, Usage
from diagnostics.trace_contract import TraceRecorder, validate_trace_events
from evaluation import cwq50_harness as harness
from relational.executor import ExecutionResult, RelationalExecutor
from relational.plan import RelationalPlan
from relational.sparql_adapter import RelationalSparqlAdapter, SparqlDispatchDenied
from relational.trace_adapter import append_execution_events, trace_state


class OfflineMockSparqlService(Protocol):
    offline_mock_only: bool

    def execute(self, query: str, *, timeout_seconds: float) -> Mapping[str, Any]:
        """Return mock SPARQL JSON metadata; honor the finite timeout argument."""


class Cwq50RunError(RuntimeError):
    """The runner cannot safely construct the requested offline artifacts."""


@dataclass(frozen=True, slots=True)
class OfflineRunBudget:
    max_total_sparql_attempts: int = 10_000
    max_attempts_per_question_method: int = 100
    max_retries_per_query: int = 1
    max_request_timeout_seconds: float = 5.0
    max_total_wall_seconds: float = 300.0

    def __post_init__(self) -> None:
        for name in ("max_total_sparql_attempts", "max_attempts_per_question_method"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.max_retries_per_query) is not int or self.max_retries_per_query < 0:
            raise ValueError("max_retries_per_query must be a non-negative integer")
        for name in ("max_request_timeout_seconds", "max_total_wall_seconds"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")


class _FreebaseNamespaceBackend:
    @staticmethod
    def format_entity_node(entity_id: str) -> str:
        return "ns:" + entity_id.removeprefix("ns:")

    @staticmethod
    def format_relation_node(relation_id: str) -> str:
        return "ns:" + relation_id.removeprefix("ns:")

    @staticmethod
    def normalize_uri(value: str) -> str:
        for prefix in ("http://rdf.freebase.com/ns/", "https://rdf.freebase.com/ns/"):
            if value.startswith(prefix):
                return value[len(prefix):]
        return value


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _response_row_count(response: Any) -> int:
    if not isinstance(response, Mapping):
        return 0
    rows = response.get("rows")
    return len(rows) if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes, bytearray)) else 0


def _retryable_response(response: Any) -> bool:
    if not isinstance(response, Mapping):
        return False
    status = str(response.get("status", "")).strip().casefold()
    status_code = response.get("status_code")
    return status in {"timeout", "timed_out", "unavailable", "temporary_error", "server_error"} or (
        isinstance(status_code, int) and not isinstance(status_code, bool) and status_code in {429, 500, 502, 503, 504}
    )


class BudgetedMockSparqlTransport:
    """One bounded physical SPARQL attempt per injected mock service call."""

    def __init__(
        self,
        service: OfflineMockSparqlService,
        *,
        budget: RequestBudget,
        question_id: str,
        method: str,
        run_id: str,
        max_retries: int,
        max_request_timeout_seconds: float,
    ) -> None:
        if getattr(service, "offline_mock_only", False) is not True or not callable(getattr(service, "execute", None)):
            raise Cwq50RunError("runner accepts only services marked offline_mock_only with execute(query, timeout_seconds)")
        self.service = service
        self.budget = budget
        self.case_method = f"{question_id}:{method}"
        self.run_id = run_id
        self.max_retries = max_retries
        self.max_request_timeout_seconds = max_request_timeout_seconds
        self.attempts: list[dict[str, Any]] = []
        self._logical_query_number = 0

    def __call__(self, query: str) -> Mapping[str, Any]:
        if not isinstance(query, str):
            raise TypeError("rendered SPARQL query must be text")
        self._logical_query_number += 1
        query_bytes = query.encode("utf-8")
        query_hash = hashlib.sha256(query_bytes).hexdigest()
        for attempt_no in range(1, self.max_retries + 2):
            request_id = f"{self.run_id}:sparql:{self._logical_query_number:04d}:{attempt_no:02d}"
            started = time.monotonic()
            try:
                response = self.budget.sparql(
                    self.case_method,
                    send_once=lambda timeout_seconds: self.service.execute(
                        query,
                        timeout_seconds=min(timeout_seconds, self.max_request_timeout_seconds),
                    ),
                )
            except BudgetExceeded as exc:
                self.attempts.append({
                    "request_id": request_id,
                    "attempt_no": attempt_no,
                    "service": "sparql",
                    "outcome": "denied_before_dispatch",
                    "request_sha256": query_hash,
                    "dispatched": False,
                    "retry": attempt_no > 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "query_bytes": len(query_bytes),
                    "response_rows": 0,
                    "cost_usd": 0.0,
                    "latency_ms": max(0.0, (time.monotonic() - started) * 1000),
                })
                raise SparqlDispatchDenied(str(exc)) from exc
            except (TimeoutError, ConnectionError) as exc:
                self.attempts.append({
                    "request_id": request_id,
                    "attempt_no": attempt_no,
                    "service": "sparql",
                    "outcome": "failed",
                    "request_sha256": query_hash,
                    "dispatched": True,
                    "retry": attempt_no > 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "query_bytes": len(query_bytes),
                    "response_rows": 0,
                    "cost_usd": 0.0,
                    "latency_ms": max(0.0, (time.monotonic() - started) * 1000),
                })
                if attempt_no <= self.max_retries:
                    continue
                raise exc
            except Exception as exc:
                self.attempts.append({
                    "request_id": request_id,
                    "attempt_no": attempt_no,
                    "service": "sparql",
                    "outcome": "failed",
                    "request_sha256": query_hash,
                    "dispatched": True,
                    "retry": attempt_no > 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "query_bytes": len(query_bytes),
                    "response_rows": 0,
                    "cost_usd": 0.0,
                    "latency_ms": max(0.0, (time.monotonic() - started) * 1000),
                })
                raise exc

            rows = _response_row_count(response)
            outcome = "failed" if _retryable_response(response) else "completed"
            self.attempts.append({
                "request_id": request_id,
                "attempt_no": attempt_no,
                "service": "sparql",
                "outcome": outcome,
                "request_sha256": query_hash,
                "dispatched": True,
                "retry": attempt_no > 1,
                "input_tokens": 0,
                "output_tokens": 0,
                "query_bytes": len(query_bytes),
                "response_rows": rows,
                "cost_usd": 0.0,
                "latency_ms": max(0.0, (time.monotonic() - started) * 1000),
            })
            if outcome == "failed" and attempt_no <= self.max_retries:
                continue
            return response
        raise AssertionError("bounded retry loop exited unexpectedly")


def _typed_result_rows(result: ExecutionResult, plan: RelationalPlan) -> list[dict[str, Any]]:
    if result.state.value != "complete":
        return []
    atoms = harness._plan_atoms(plan.root)
    observed_sources: list[tuple[dict[str, Any], str]] = []
    for event in result.events:
        if event.get("event_type") != "query_completed":
            continue
        for provenance in event.get("atom_provenance_by_row", ()):
            if not isinstance(provenance, Mapping):
                continue
            row_id = provenance.get("returned_query_row_id")
            for source in provenance.get("atom_sources", ()):
                if isinstance(source, Mapping) and isinstance(row_id, str):
                    observed_sources.append((dict(source), row_id))

    rows: list[dict[str, Any]] = []
    for row in result.rows:
        expected = harness._expected_atom_sources(atoms, row.bindings)
        actual_sources = []
        for source in expected:
            match = next((
                observed_id
                for traced, observed_id in observed_sources
                if {key: value for key, value in traced.items() if key != "observed_query_row_id"} == source
                and observed_id in row.source_row_ids
            ), None)
            if match is None:
                raise Cwq50RunError("complete result lacks trace-backed provenance for a plan atom")
            actual_sources.append({**source, "observed_query_row_id": match})
        rows.append({
            "bindings": {name: value.to_dict() for name, value in sorted(row.bindings.items())},
            "observed_query_row_ids": list(row.source_row_ids),
            "logical_atom_sources": actual_sources,
        })
    return rows


def _record_one(
    *,
    question_id: str,
    ordinal: int,
    plan: RelationalPlan,
    method: str,
    condition: Mapping[str, Any],
    paired_config_sha256: str,
    shared_execution_config_sha256: str,
    manifest_sha256: str,
    service: OfflineMockSparqlService,
    budget: RequestBudget,
    run_budget: OfflineRunBudget,
    output_root: Path,
) -> dict[str, Any]:
    run_id = f"synthetic-{method}-{ordinal:03d}-{plan.sha256[:8]}"
    execution_started = time.monotonic()
    transport = BudgetedMockSparqlTransport(
        service,
        budget=budget,
        question_id=question_id,
        method=method,
        run_id=run_id,
        max_retries=run_budget.max_retries_per_query,
        max_request_timeout_seconds=run_budget.max_request_timeout_seconds,
    )
    adapter = RelationalSparqlAdapter(_FreebaseNamespaceBackend(), query_executor=transport)
    result = RelationalExecutor(
        adapter,
        execution_id=run_id,
        conjunction_pushdown=(method == "treatment"),
    ).execute(plan)
    elapsed_ms = max(0.0, (time.monotonic() - execution_started) * 1000)
    condition_hash = condition["config_sha256"]
    trace = TraceRecorder(
        dataset="cwq50_synthetic_mock",
        question_id=question_id,
        cohort_hash=manifest_sha256,
        method=method,
        run_id=run_id,
        config_hash=condition_hash,
    )
    append_execution_events(result, trace)
    for attempt in transport.attempts:
        trace.record_request_attempt(
            service="sparql",
            request_id=attempt["request_id"],
            attempt_no=attempt["attempt_no"],
            outcome=attempt["outcome"],
            parent_operation_id=run_id,
            latency_ms=attempt["latency_ms"],
            cost_usd=attempt["cost_usd"],
            cost_source="synthetic_mock_zero",
            query_sha256=attempt["request_sha256"],
        )
    ledger = {
        "schema": "cwq50.request-ledger.v1",
        "question_id": question_id,
        "run_id": run_id,
        "attempts": [
            {key: value for key, value in attempt.items() if key != "latency_ms"}
            for attempt in transport.attempts
        ],
    }
    cost = sum(float(attempt["cost_usd"]) for attempt in transport.attempts)
    retries = sum(bool(attempt["retry"]) for attempt in transport.attempts)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=len(transport.attempts),
        retries=retries,
        input_tokens=0,
        output_tokens=0,
        latency_ms=elapsed_ms,
        cost_usd=cost,
        cost_source="synthetic_mock_zero",
    )
    trace.finish(terminal_status=trace_state(result.state))
    trace_events = list(trace.events)
    trace_errors = validate_trace_events(trace_events)
    if trace_errors:
        raise Cwq50RunError(f"generated trace failed validation: {','.join(trace_errors)}")

    trace_relative = Path(method) / "traces" / f"{ordinal:03d}.json"
    ledger_relative = Path(method) / "ledgers" / f"{ordinal:03d}.json"
    trace_path = output_root / trace_relative
    ledger_path = output_root / ledger_relative
    trace_bytes = _json_bytes(trace_events)
    ledger_bytes = _json_bytes(ledger)
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    trace_path.write_bytes(trace_bytes)
    ledger_path.write_bytes(ledger_bytes)
    typed_rows = _typed_result_rows(result, plan)
    attempt_count = len(transport.attempts)
    record = {
        "schema": harness.EXECUTION_RECORD_SCHEMA,
        "question_id": question_id,
        "run_id": run_id,
        "plan_sha256": plan.sha256,
        "commit_sha": condition["commit_sha"],
        "config_sha256": condition["config_sha256"],
        "paired_config_sha256": paired_config_sha256,
        "shared_execution_config_sha256": shared_execution_config_sha256,
        "completeness": result.state.value,
        "typed_result_rows": typed_rows,
        # Executor row order is not a ranking signal; leave H@1 unavailable.
        "ranked_answer_ids": None,
        "accounting": {
            "llm_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "sparql_attempts": attempt_count,
            "sparql_dispatched": sum(bool(attempt["dispatched"]) for attempt in transport.attempts),
            "retries": retries,
            "query_bytes": sum(int(attempt["query_bytes"]) for attempt in transport.attempts),
            "physical_response_rows": sum(int(attempt["response_rows"]) for attempt in transport.attempts),
            "captured_result_rows": len(typed_rows),
            "elapsed_ms": elapsed_ms,
            "cost_usd": cost,
            "request_ledger_path": str(ledger_relative),
            "request_ledger_sha256": hashlib.sha256(ledger_bytes).hexdigest(),
        },
        "trace_path": str(trace_relative),
        "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
    }
    return record


def run_offline_paired(
    *,
    manifest_path: str | Path,
    plan_inputs_path: str | Path,
    plan_set_path: str | Path,
    paired_config_path: str | Path,
    output_dir: str | Path,
    service: OfflineMockSparqlService,
    run_budget: OfflineRunBudget = OfflineRunBudget(),
) -> dict[str, Any]:
    """Run both frozen strategies using identical validated typed plans.

    Artifacts are always labeled `cwq50_synthetic_mock`. They are not eligible
    for reporting as CWQ results, regardless of the input cohort paths.
    """
    if getattr(service, "offline_mock_only", False) is not True:
        raise Cwq50RunError("live transports are disabled; service must be explicitly marked offline_mock_only")
    question_ids = harness.load_frozen_manifest(
        manifest_path,
        expected_sha256=harness.FROZEN_CWQ50_MANIFEST_SHA256,
    )
    plan_inputs_hash = harness.validate_plan_inputs(plan_inputs_path, question_ids)
    plans, plan_set_hash = harness.validate_plan_set(plan_set_path, question_ids)
    config_path = Path(paired_config_path)
    config = harness._validate_config(
        harness._read_json(config_path, "paired execution config"),
        manifest_sha256=harness.FROZEN_CWQ50_MANIFEST_SHA256,
        plan_inputs_sha256=plan_inputs_hash,
        plan_set_sha256=plan_set_hash,
    )
    paired_config_hash = hashlib.sha256(config_path.read_bytes()).hexdigest()
    manifest_hash = harness.FROZEN_CWQ50_MANIFEST_SHA256
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    if any(output_root.iterdir()):
        raise Cwq50RunError("output directory must be empty so existing artifacts are never overwritten")

    case_methods = {
        f"{question_id}:{method}"
        for question_id in question_ids
        for method in ("control", "treatment")
    }
    budget = RequestBudget(
        total=Usage(sparql_attempts=run_budget.max_total_sparql_attempts),
        per_case_method=Usage(sparql_attempts=run_budget.max_attempts_per_question_method),
        case_methods=case_methods,
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=run_budget.max_total_wall_seconds,
    )

    records_by_method: dict[str, list[dict[str, Any]]] = {"control": [], "treatment": []}
    stopped_by_budget = False
    for method in ("control", "treatment"):
        condition = config["conditions"][method]
        for ordinal, question_id in enumerate(question_ids, start=1):
            if budget.reserved.sparql_attempts >= run_budget.max_total_sparql_attempts:
                stopped_by_budget = True
                break
            record = _record_one(
                question_id=question_id,
                ordinal=ordinal,
                plan=plans[question_id],
                method=method,
                condition=condition,
                paired_config_sha256=paired_config_hash,
                shared_execution_config_sha256=config["shared_execution_config_sha256"],
                manifest_sha256=manifest_hash,
                service=service,
                budget=budget,
                run_budget=run_budget,
                output_root=output_root,
            )
            records_by_method[method].append(record)
            if record["accounting"]["sparql_attempts"] > 0 and record["accounting"]["sparql_dispatched"] == 0:
                stopped_by_budget = True
                break
        payload = "".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records_by_method[method])
        (output_root / f"{method}.jsonl").write_text(payload, encoding="utf-8")
        if stopped_by_budget:
            break

    all_records_complete = (
        len(records_by_method["control"]) == len(question_ids)
        and len(records_by_method["treatment"]) == len(question_ids)
        and all(record["completeness"] == "complete" for rows in records_by_method.values() for record in rows)
    )
    return {
        "status": (
            "blocked_budget_exhausted" if stopped_by_budget
            else "synthetic_mock_complete" if all_records_complete
            else "synthetic_mock_incomplete"
        ),
        "dataset_label": "cwq50_synthetic_mock",
        "question_count": len(question_ids),
        "control_record_count": len(records_by_method["control"]),
        "treatment_record_count": len(records_by_method["treatment"]),
        "reserved_sparql_attempts": budget.reserved.sparql_attempts,
        "limits": {
            "max_total_sparql_attempts": run_budget.max_total_sparql_attempts,
            "max_attempts_per_question_method": run_budget.max_attempts_per_question_method,
            "max_retries_per_query": run_budget.max_retries_per_query,
            "max_request_timeout_seconds": run_budget.max_request_timeout_seconds,
            "max_total_wall_seconds": run_budget.max_total_wall_seconds,
            "model_requests": 0,
            "tokens": 0,
            "spend_usd": 0.0,
        },
        "output_dir": str(output_root),
    }
