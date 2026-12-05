"""Apply the shared request ledger to deterministic injected SPARQL fixtures.

This adapter is for offline experiments only. ``QueryExecutor`` has no timeout,
retry, or redirect controls, so wrapping it cannot make a live transport safe.
Live callers must reserve at the physical single-attempt send boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import math
from threading import Lock
from typing import Any

from .request_budget import BudgetExceeded, RequestBudget
from relational.sparql_adapter import SparqlDispatchDenied


class OfflineBudgetedQueryExecutor:
    """Reserve one run-level SPARQL attempt for each injected fixture call."""

    def __init__(
        self,
        query_executor: Callable[[str], Mapping[str, Any] | None],
        budget: RequestBudget,
        case_method: tuple[str, str],
    ) -> None:
        if not callable(query_executor):
            raise TypeError("query_executor must be callable")
        if not isinstance(budget, RequestBudget):
            raise TypeError("budget must be a RequestBudget")
        if (
            not isinstance(case_method, tuple)
            or len(case_method) != 2
            or any(not isinstance(value, str) or not value.strip() for value in case_method)
        ):
            raise ValueError("case_method must be a (question_id, method) pair")
        self.query_executor = query_executor
        self.budget = budget
        self.case_method = case_method
        self.attempts: list[dict[str, object]] = []
        self.transport_calls = 0
        self.denied_calls = 0
        self._sequence = 0
        self._lock = Lock()

    def __call__(self, query: str) -> Mapping[str, Any] | None:
        if not isinstance(query, str) or not query:
            raise ValueError("query must be a non-empty string")
        query_sha256 = hashlib.sha256(query.encode("utf-8")).hexdigest()
        with self._lock:
            self._sequence += 1
            attempt_no = self._sequence
        request_id = f"offline-sparql-{attempt_no:04d}"
        dispatched = False
        reserved_before = self.budget.reserved.sparql_attempts

        def send_once(*, timeout_seconds: float) -> Mapping[str, Any] | None:
            nonlocal dispatched
            if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
                raise TimeoutError("request budget supplied no remaining time")
            dispatched = True
            with self._lock:
                self.transport_calls += 1
            return self.query_executor(query)

        try:
            result = self.budget.sparql(self.case_method, send_once=send_once)
        except BudgetExceeded as exc:
            if dispatched:
                self._record(
                    request_id, attempt_no, query_sha256, "failed", str(exc),
                    self.budget.reserved.sparql_attempts > reserved_before,
                )
                raise
            self.denied_calls += 1
            self._record(
                request_id, attempt_no, query_sha256, "denied_before_dispatch", str(exc),
                self.budget.reserved.sparql_attempts > reserved_before,
            )
            raise SparqlDispatchDenied(str(exc)) from exc
        except Exception as exc:
            self._record(
                request_id, attempt_no, query_sha256, "failed", type(exc).__name__,
                self.budget.reserved.sparql_attempts > reserved_before,
            )
            raise
        self._record(
            request_id, attempt_no, query_sha256, "completed", None,
            self.budget.reserved.sparql_attempts > reserved_before,
        )
        return result

    def _record(
        self,
        request_id: str,
        attempt_no: int,
        query_sha256: str,
        outcome: str,
        failure_reason: str | None,
        reservation_made: bool,
    ) -> None:
        self.attempts.append({
            "service": "sparql",
            "request_id": request_id,
            "attempt_no": attempt_no,
            "outcome": outcome,
            "query_sha256": query_sha256,
            "failure_reason": failure_reason,
            "reservation_made": reservation_made,
        })
