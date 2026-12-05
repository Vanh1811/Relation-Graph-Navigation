"""Reserve conservative request budgets before calling an injected transport."""

from dataclasses import dataclass, fields
from threading import Lock
from time import monotonic


class BudgetExceeded(RuntimeError):
    """A request was denied before dispatch."""


@dataclass(frozen=True)
class Usage:
    model_requests: int = 0
    sparql_attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_nusd: int = 0

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{field.name} must be a nonnegative integer")

    def __add__(self, other):
        return Usage(*(getattr(self, f.name) + getattr(other, f.name) for f in fields(self)))

    def exceeded(self, limit):
        return next(
            (f.name for f in fields(self) if getattr(self, f.name) > getattr(limit, f.name)),
            None,
        )


class RequestBudget:
    """Share one reservation ledger across methods, cases, and retry attempts.

    Each injected transport must make at most one physical attempt and honor
    the supplied timeout. Input token bounds and price ceilings must be verified
    for the chosen provider before using this with a live transport. Reservations
    stay charged even when a transport raises or returns an unknown outcome.
    """

    def __init__(
        self, *, total: Usage, per_case_method: Usage, case_methods,
        input_nusd_per_token: int, output_nusd_per_token: int,
        wall_seconds: float, clock=monotonic,
    ):
        if (
            type(input_nusd_per_token) is not int or input_nusd_per_token <= 0
            or type(output_nusd_per_token) is not int or output_nusd_per_token <= 0
        ):
            raise ValueError("Positive integer token price ceilings are required")
        if not 0 < wall_seconds < float("inf"):
            raise ValueError("A finite positive wall time is required")
        self._total = total
        self._per_case_method = per_case_method
        self._case_methods = frozenset(case_methods)
        self._rates = input_nusd_per_token, output_nusd_per_token
        self._clock = clock
        self._deadline = clock() + wall_seconds
        self._reserved = Usage()
        self._cases = {}
        self._lock = Lock()

    @property
    def reserved(self):
        with self._lock:
            return self._reserved

    def _dispatch(self, case_method, reservation, send_once):
        with self._lock:
            if case_method not in self._case_methods:
                raise BudgetExceeded("Question and method are outside the run scope")
            remaining = self._deadline - self._clock()
            if remaining <= 0:
                raise BudgetExceeded("Run deadline reached")
            next_total = self._reserved + reservation
            next_case = self._cases.get(case_method, Usage()) + reservation
            exceeded = next_total.exceeded(self._total)
            if exceeded:
                raise BudgetExceeded(f"Run limit reached for {exceeded}")
            exceeded = next_case.exceeded(self._per_case_method)
            if exceeded:
                raise BudgetExceeded(f"Question-method limit reached for {exceeded}")
            self._reserved = next_total
            self._cases[case_method] = next_case
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            raise BudgetExceeded("Run deadline reached before dispatch")
        return send_once(timeout_seconds=remaining)

    def model(self, case_method, *, input_token_bound, max_output_tokens, send_once):
        if (
            type(input_token_bound) is not int or input_token_bound <= 0
            or type(max_output_tokens) is not int or max_output_tokens <= 0
        ):
            raise ValueError("Positive integer token bounds are required")
        input_rate, output_rate = self._rates
        return self._dispatch(
            case_method,
            Usage(
                model_requests=1, input_tokens=input_token_bound,
                output_tokens=max_output_tokens,
                cost_nusd=input_token_bound * input_rate + max_output_tokens * output_rate,
            ),
            send_once,
        )

    def sparql(self, case_method, *, send_once):
        return self._dispatch(case_method, Usage(sparql_attempts=1), send_once)
