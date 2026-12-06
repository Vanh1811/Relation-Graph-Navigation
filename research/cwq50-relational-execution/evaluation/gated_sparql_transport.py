"""Fake-only implementation of the bounded SPARQL transport contract.

This module deliberately ships no production HTTP client. It exercises the
guards against an injected client marked ``offline_test_only`` so the future
live adapter can be reviewed against the same policy without making requests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import threading
import time
from typing import Any, Mapping, Protocol
from urllib.parse import urlsplit

from relational.sparql_adapter import SparqlDispatchDenied


class GatedTransportError(RuntimeError):
    """A response or policy violation prevents a complete execution."""


@dataclass(frozen=True, slots=True)
class SparqlTransportPolicy:
    endpoint: str
    endpoint_allowlist: tuple[str, ...]
    max_total_attempts: int
    max_attempts_per_question_method: int
    max_retries_per_query: int
    request_timeout_seconds: float
    max_total_wall_seconds: float
    max_total_spend_usd: float
    max_cost_per_attempt_usd: float
    max_query_bytes: int = 262_144
    max_response_bytes: int = 10_000_000
    live_dispatch_enabled: bool = False
    approval_reference: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.endpoint, str) or not self.endpoint:
            raise ValueError("endpoint must be an exact HTTPS URL")
        if not isinstance(self.endpoint_allowlist, tuple) or not self.endpoint_allowlist:
            raise ValueError("endpoint_allowlist must be a non-empty tuple of exact URLs")
        if len(set(self.endpoint_allowlist)) != len(self.endpoint_allowlist):
            raise ValueError("endpoint_allowlist must not contain duplicates")
        for endpoint in self.endpoint_allowlist:
            parts = urlsplit(endpoint)
            if (
                parts.scheme != "https"
                or not parts.hostname
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
            ):
                raise ValueError("allowlisted endpoints must be credential-free HTTPS URLs without query or fragment")
        if self.endpoint not in self.endpoint_allowlist:
            raise ValueError("selected endpoint is not an exact allowlist member")
        for name in (
            "max_total_attempts",
            "max_attempts_per_question_method",
            "max_query_bytes",
            "max_response_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.max_retries_per_query) is not int or self.max_retries_per_query < 0:
            raise ValueError("max_retries_per_query must be a non-negative integer")
        for name in (
            "request_timeout_seconds",
            "max_total_wall_seconds",
            "max_total_spend_usd",
            "max_cost_per_attempt_usd",
        ):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive; UNKNOWN is not executable")
        if self.max_cost_per_attempt_usd > self.max_total_spend_usd:
            raise ValueError("spend cap must cover at least one maximum-cost attempt")
        if type(self.live_dispatch_enabled) is not bool:
            raise ValueError("live_dispatch_enabled must be a boolean")
        if self.live_dispatch_enabled and (
            not isinstance(self.approval_reference, str) or not self.approval_reference.strip()
        ):
            raise ValueError("enabled dispatch requires a recorded approval reference")


@dataclass(frozen=True, slots=True)
class SparqlHttpResponse:
    status_code: int
    final_url: str
    redirect_count: int
    headers: Mapping[str, str]
    body: bytes

    def __post_init__(self) -> None:
        if type(self.status_code) is not int or not 100 <= self.status_code <= 599:
            raise ValueError("status_code must be an HTTP status integer")
        if not isinstance(self.final_url, str) or not self.final_url:
            raise ValueError("final_url must be non-empty text")
        if type(self.redirect_count) is not int or self.redirect_count < 0:
            raise ValueError("redirect_count must be a non-negative integer")
        if not isinstance(self.headers, Mapping) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.headers.items()
        ):
            raise ValueError("headers must map strings to strings")
        if not isinstance(self.body, bytes):
            raise ValueError("body must be response bytes")


class SingleAttemptSparqlClient(Protocol):
    """Injected client contract; implementations must not retry or redirect."""

    offline_test_only: bool
    automatic_retries: int
    follows_redirects: bool

    def request_once(
        self,
        endpoint: str,
        query: str,
        *,
        timeout_seconds: float,
        allow_redirects: bool,
        automatic_retries: int,
        max_response_bytes: int,
    ) -> SparqlHttpResponse: ...


@dataclass(slots=True)
class SharedSparqlBudget:
    policy: SparqlTransportPolicy
    clock: Any = time.monotonic
    started_at: float = field(init=False)
    reserved_attempts: int = field(default=0, init=False)
    reserved_spend_usd: float = field(default=0.0, init=False)
    attempts_by_case: dict[str, int] = field(default_factory=dict, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self.started_at = self.clock()

    def reserve(self, case_key: str) -> tuple[float, int]:
        with self._lock:
            elapsed = self.clock() - self.started_at
            if elapsed >= self.policy.max_total_wall_seconds:
                raise SparqlDispatchDenied("TOTAL_WALL_TIME_CAP")
            case_count = self.attempts_by_case.get(case_key, 0)
            if self.reserved_attempts >= self.policy.max_total_attempts:
                raise SparqlDispatchDenied("TOTAL_PHYSICAL_ATTEMPT_CAP")
            if case_count >= self.policy.max_attempts_per_question_method:
                raise SparqlDispatchDenied("QUESTION_METHOD_ATTEMPT_CAP")
            next_spend = self.reserved_spend_usd + self.policy.max_cost_per_attempt_usd
            if next_spend > self.policy.max_total_spend_usd + 1e-12:
                raise SparqlDispatchDenied("TOTAL_SPEND_CAP")
            self.reserved_attempts += 1
            self.attempts_by_case[case_key] = case_count + 1
            self.reserved_spend_usd = next_spend
            remaining = self.policy.max_total_wall_seconds - elapsed
            return min(self.policy.request_timeout_seconds, remaining), case_count + 1


class GatedSparqlTransport:
    """Bounded SPARQL query executor tested only with injected fake clients."""

    RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

    def __init__(
        self,
        client: SingleAttemptSparqlClient,
        *,
        policy: SparqlTransportPolicy,
        budget: SharedSparqlBudget,
        question_id: str,
        method: str,
        run_id: str,
    ) -> None:
        if getattr(client, "offline_test_only", False) is not True:
            raise GatedTransportError("no production HTTP client is included; this transport accepts offline fakes only")
        if type(getattr(client, "automatic_retries", None)) is not int or client.automatic_retries != 0:
            raise GatedTransportError("injected client must disable hidden automatic retries")
        if getattr(client, "follows_redirects", None) is not False:
            raise GatedTransportError("injected client must disable automatic redirects")
        if budget.policy != policy:
            raise GatedTransportError("shared budget policy does not match transport policy")
        for label, value in (("question_id", question_id), ("method", method), ("run_id", run_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{label} must be a non-empty string")
        self.client = client
        self.policy = policy
        self.budget = budget
        self.case_key = f"{question_id}:{method}"
        self.run_id = run_id
        self.logical_queries = 0
        self.attempts: list[dict[str, Any]] = []

    @staticmethod
    def _header(headers: Mapping[str, str], name: str) -> str | None:
        return next((value for key, value in headers.items() if key.casefold() == name.casefold()), None)

    @staticmethod
    def _decode_result(body: bytes) -> list[dict[str, Any]]:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GatedTransportError("MALFORMED_JSON") from exc
        if not isinstance(payload, Mapping):
            raise GatedTransportError("MALFORMED_SPARQL_RESULT")
        head = payload.get("head")
        results = payload.get("results")
        if not isinstance(head, Mapping) or not isinstance(head.get("vars"), list):
            raise GatedTransportError("MALFORMED_SPARQL_HEAD")
        variables = head["vars"]
        if any(not isinstance(name, str) or not name for name in variables):
            raise GatedTransportError("MALFORMED_SPARQL_VARIABLES")
        if not isinstance(results, Mapping) or not isinstance(results.get("bindings"), list):
            raise GatedTransportError("MALFORMED_SPARQL_BINDINGS")
        rows = results["bindings"]
        for row in rows:
            if not isinstance(row, Mapping) or not set(row).issubset(set(variables)):
                raise GatedTransportError("MALFORMED_SPARQL_ROW")
            for binding in row.values():
                if (
                    not isinstance(binding, Mapping)
                    or not isinstance(binding.get("type"), str)
                    or not isinstance(binding.get("value"), str)
                ):
                    raise GatedTransportError("MALFORMED_SPARQL_BINDING")
        return rows

    def _record(
        self,
        *,
        request_id: str,
        attempt_no: int,
        query_hash: str,
        query_bytes: int,
        started: float,
        outcome: str,
        dispatched: bool,
        cost_usd: float,
        status_code: int | None = None,
        response: SparqlHttpResponse | None = None,
        failure_code: str | None = None,
    ) -> None:
        body = response.body if response is not None and isinstance(response.body, bytes) else b""
        self.attempts.append(
            {
                "request_id": request_id,
                "attempt_no": attempt_no,
                "service": "sparql",
                "outcome": outcome,
                "request_sha256": query_hash,
                "dispatched": dispatched,
                "retry": attempt_no > 1,
                "input_tokens": 0,
                "output_tokens": 0,
                "query_bytes": query_bytes,
                "response_bytes": len(body),
                "response_sha256": hashlib.sha256(body).hexdigest() if body else None,
                "response_rows": 0,
                "cost_usd": cost_usd,
                "latency_ms": max(0.0, (self.budget.clock() - started) * 1000),
                "http_status": status_code,
                "redirect_count": response.redirect_count if response is not None else 0,
                "final_url_matches_allowlist": response.final_url == self.policy.endpoint if response is not None else None,
                "failure_code": failure_code,
            }
        )

    def __call__(self, query: str) -> Mapping[str, Any]:
        if not isinstance(query, str) or not query:
            raise TypeError("SPARQL query must be non-empty text")
        self.logical_queries += 1
        encoded = query.encode("utf-8")
        query_hash = hashlib.sha256(encoded).hexdigest()
        if len(encoded) > self.policy.max_query_bytes:
            request_id = f"{self.run_id}:sparql:{self.logical_queries:04d}:01"
            started = self.budget.clock()
            self._record(
                request_id=request_id,
                attempt_no=1,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="denied_before_dispatch",
                dispatched=False,
                cost_usd=0.0,
                failure_code="QUERY_SIZE_CAP",
            )
            raise SparqlDispatchDenied("QUERY_SIZE_CAP")
        if not self.policy.live_dispatch_enabled:
            request_id = f"{self.run_id}:sparql:{self.logical_queries:04d}:01"
            started = self.budget.clock()
            self._record(
                request_id=request_id,
                attempt_no=1,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="denied_before_dispatch",
                dispatched=False,
                cost_usd=0.0,
                failure_code="LIVE_DISPATCH_DISABLED",
            )
            raise SparqlDispatchDenied("LIVE_DISPATCH_DISABLED")

        for attempt_no in range(1, self.policy.max_retries_per_query + 2):
            request_id = f"{self.run_id}:sparql:{self.logical_queries:04d}:{attempt_no:02d}"
            started = self.budget.clock()
            try:
                timeout_seconds, _ = self.budget.reserve(self.case_key)
            except SparqlDispatchDenied as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="denied_before_dispatch",
                    dispatched=False,
                    cost_usd=0.0,
                    failure_code=exc.reason,
                )
                raise

            try:
                response = self.client.request_once(
                    self.policy.endpoint,
                    query,
                    timeout_seconds=timeout_seconds,
                    allow_redirects=False,
                    automatic_retries=0,
                    max_response_bytes=self.policy.max_response_bytes,
                )
            except TimeoutError:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="timeout",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="TIMEOUT",
                )
                if attempt_no <= self.policy.max_retries_per_query:
                    continue
                raise
            except Exception as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="CLIENT_FAILURE",
                )
                raise GatedTransportError("CLIENT_FAILURE") from exc

            if not isinstance(response, SparqlHttpResponse):
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="INVALID_HTTP_RESPONSE",
                )
                raise GatedTransportError("INVALID_HTTP_RESPONSE")

            if (
                response.final_url != self.policy.endpoint
                or response.redirect_count != 0
                or 300 <= response.status_code < 400
            ):
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="redirect_rejected",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code="REDIRECT_REJECTED",
                )
                raise GatedTransportError("REDIRECT_REJECTED")

            if response.status_code in self.RETRYABLE_STATUS_CODES:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="retryable_http_failure",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=f"HTTP_{response.status_code}",
                )
                if attempt_no <= self.policy.max_retries_per_query:
                    continue
                raise GatedTransportError(f"HTTP_{response.status_code}")

            if not 200 <= response.status_code < 300:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=f"HTTP_{response.status_code}",
                )
                raise GatedTransportError(f"HTTP_{response.status_code}")

            content_type = self._header(response.headers, "content-type") or ""
            if content_type.split(";", 1)[0].strip().casefold() != "application/sparql-results+json":
                failure = "UNEXPECTED_CONTENT_TYPE"
                rows: list[dict[str, Any]] = []
            elif len(response.body) > self.policy.max_response_bytes:
                failure = "RESPONSE_SIZE_CAP"
                rows = []
            else:
                try:
                    rows = self._decode_result(response.body)
                    failure = None
                except GatedTransportError as exc:
                    failure = str(exc)
                    rows = []
            if failure is not None:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=failure,
                )
                raise GatedTransportError(failure)

            self._record(
                request_id=request_id,
                attempt_no=attempt_no,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="completed",
                dispatched=True,
                cost_usd=self.policy.max_cost_per_attempt_usd,
                status_code=response.status_code,
                response=response,
            )
            self.attempts[-1]["response_rows"] = len(rows)
            return {"status": "ok", "rows": rows}

        raise AssertionError("bounded retry loop exited unexpectedly")
