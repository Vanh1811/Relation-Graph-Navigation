"""Offline checks that exhausted reservations never dispatch a fake request."""

import unittest
from dataclasses import replace
from unittest.mock import Mock

from diagnostics.request_budget import BudgetExceeded, RequestBudget, Usage


CASE = ("fixture-1", "cor")
OTHER = ("fixture-1", "tgar_v1_1_3")
LIMITS = Usage(model_requests=2, sparql_attempts=2, input_tokens=100, output_tokens=40, cost_nusd=1000)


def make_budget(*, total=LIMITS, per_case_method=LIMITS, clock=lambda: 0):
    return RequestBudget(
        total=total, per_case_method=per_case_method, case_methods=[CASE, OTHER],
        input_nusd_per_token=2, output_nusd_per_token=5, wall_seconds=10, clock=clock,
    )


class RequestBudgetTests(unittest.TestCase):
    def test_unknown_outcome_keeps_reservation_and_counts_against_retry(self):
        budget = make_budget(per_case_method=replace(LIMITS, model_requests=1))
        send = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            budget.model(CASE, input_token_bound=10, max_output_tokens=3, send_once=send)
        with self.assertRaisesRegex(BudgetExceeded, "Question-method"):
            budget.model(CASE, input_token_bound=10, max_output_tokens=3, send_once=send)
        send.assert_called_once_with(timeout_seconds=10)
        self.assertEqual(budget.reserved.cost_nusd, 35)

    def test_token_and_cost_limits_deny_before_dispatch(self):
        for field, limit in (("input_tokens", 9), ("output_tokens", 2), ("cost_nusd", 34)):
            with self.subTest(field=field):
                budget = make_budget(total=replace(LIMITS, **{field: limit}))
                send = Mock()
                with self.assertRaisesRegex(BudgetExceeded, field):
                    budget.model(CASE, input_token_bound=10, max_output_tokens=3, send_once=send)
                send.assert_not_called()
                self.assertEqual(budget.reserved, Usage())

    def test_sparql_cap_is_shared_across_methods(self):
        budget = make_budget(total=replace(LIMITS, sparql_attempts=1))
        send = Mock()
        budget.sparql(CASE, send_once=send)
        with self.assertRaisesRegex(BudgetExceeded, "sparql_attempts"):
            budget.sparql(OTHER, send_once=send)
        send.assert_called_once()

    def test_deadline_and_out_of_scope_requests_cannot_dispatch(self):
        clock = Mock(side_effect=[0, 10])
        budget = make_budget(clock=clock)
        send = Mock()
        with self.assertRaisesRegex(BudgetExceeded, "outside"):
            budget.sparql(("other", "cor"), send_once=send)
        with self.assertRaisesRegex(BudgetExceeded, "deadline"):
            budget.sparql(CASE, send_once=send)
        send.assert_not_called()
