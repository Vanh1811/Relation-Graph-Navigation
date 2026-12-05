"""Deterministic join ordering for conjunction-only relational plans."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Mapping

from .bindings import BindingValue
from .memory_adapter import MAX_FREQUENCY_VALUES
from .plan import (
    And,
    PlanNode,
    PlanValidationError,
    RelationAtom,
    RelationalPlan,
    Variable,
    relation_atom_key,
)


@dataclass(frozen=True, slots=True)
class FrequencyEstimateEvidence:
    """Digest-backed evidence for one estimated conjunctive join step."""

    atom_key: str
    shared_variables: tuple[str, ...]
    mode: str
    estimated_rows: int | None
    left_row_count: int | None
    candidate_row_count: int | None
    left_frequency_value_count: int | None
    candidate_frequency_value_count: int | None
    matching_frequency_value_count: int | None
    left_frequency_sha256: str | None
    candidate_frequency_sha256: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "atom_key": self.atom_key,
            "shared_variables": list(self.shared_variables),
            "mode": self.mode,
            "estimated_rows": self.estimated_rows,
            "left_row_count": self.left_row_count,
            "candidate_row_count": self.candidate_row_count,
            "left_frequency_value_count": self.left_frequency_value_count,
            "candidate_frequency_value_count": self.candidate_frequency_value_count,
            "matching_frequency_value_count": self.matching_frequency_value_count,
            "left_frequency_sha256": self.left_frequency_sha256,
            "candidate_frequency_sha256": self.candidate_frequency_sha256,
        }


@dataclass(frozen=True, slots=True)
class JoinCandidateEvidence:
    """One atom considered while choosing the next join-order step."""

    atom_key: str
    relation_id: str
    source_plan_index: int
    atom_variables: tuple[str, ...]
    shared_variables: tuple[str, ...]
    atom_row_estimate: int | None
    estimated_join_rows: int | None
    estimate_mode: str | None
    degree_priority: int
    selection_key: tuple[int, ...]
    selected: bool
    frequency_estimate: FrequencyEstimateEvidence | None

    def to_dict(self) -> dict[str, object]:
        return {
            "atom_key": self.atom_key,
            "relation_id": self.relation_id,
            "source_plan_index": self.source_plan_index,
            "atom_variables": list(self.atom_variables),
            "shared_variables": list(self.shared_variables),
            "atom_row_estimate": self.atom_row_estimate,
            "estimated_join_rows": self.estimated_join_rows,
            "estimate_mode": self.estimate_mode,
            "degree_priority": self.degree_priority,
            "selection_key": list(self.selection_key),
            "selected": self.selected,
            "frequency_estimate": (
                self.frequency_estimate.to_dict()
                if self.frequency_estimate is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class JoinSelectionStepEvidence:
    """All candidates and their deterministic ordering key for one step."""

    step_index: int
    selection_rule: str
    input_rows_estimate: int | None
    candidates: tuple[JoinCandidateEvidence, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "step_index": self.step_index,
            "selection_rule": self.selection_rule,
            "input_rows_estimate": self.input_rows_estimate,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
        }


@dataclass(frozen=True, slots=True)
class JoinOrderDecision:
    """A rewritten plan and relation- and atom-level planning evidence."""

    plan: RelationalPlan
    original_relation_ids: tuple[str, ...]
    planned_relation_ids: tuple[str, ...]
    estimate_by_relation: tuple[tuple[str, int | None], ...]
    shared_variables_by_step: tuple[tuple[str, tuple[str, ...]], ...]
    distinct_counts_by_relation_variable: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]
    estimated_intermediate_rows_by_step: tuple[tuple[str, int | None], ...]
    original_atom_keys: tuple[str, ...]
    planned_atom_keys: tuple[str, ...]
    estimate_by_atom: tuple[tuple[str, int | None], ...]
    distinct_counts_by_atom: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]
    shared_variables_by_atom_step: tuple[tuple[str, tuple[str, ...]], ...]
    estimated_intermediate_rows_by_atom: tuple[tuple[str, int | None], ...]
    estimated_distinct_counts_by_atom_step: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]
    frequency_estimates_by_atom_step: tuple[FrequencyEstimateEvidence, ...]
    candidate_selection_by_step: tuple[JoinSelectionStepEvidence, ...]


def _flatten_conjunction(node: PlanNode, leaves: list[RelationAtom]) -> None:
    if isinstance(node, RelationAtom):
        leaves.append(node)
        return
    if isinstance(node, And):
        _flatten_conjunction(node.left, leaves)
        _flatten_conjunction(node.right, leaves)
        return
    raise PlanValidationError("join ordering currently supports conjunctions of relation atoms only")


def _atom_variables(atom: RelationAtom) -> frozenset[str]:
    return frozenset(
        term.name
        for term in (atom.left, atom.right)
        if isinstance(term, Variable)
    )


def _cap_distinct_counts(
    counts: Mapping[str, int],
    estimated_rows: int | None,
) -> dict[str, int]:
    if estimated_rows is None:
        return dict(counts)
    return {variable: min(count, estimated_rows) for variable, count in counts.items()}


def _checked_counts(values: Mapping[str, int], *, label: str) -> dict[str, int]:
    checked: dict[str, int] = {}
    for key, count in values.items():
        if not isinstance(key, str) or not key.strip():
            raise PlanValidationError(f"{label} keys must be non-empty strings")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise PlanValidationError(f"{label} counts must be non-negative integers")
        checked[key] = count
    return checked


def _checked_distinct_counts(
    values: Mapping[str, Mapping[str, int]],
    *,
    label: str,
) -> dict[str, dict[str, int]]:
    checked: dict[str, dict[str, int]] = {}
    for key, variable_counts in values.items():
        if not isinstance(key, str) or not key.strip():
            raise PlanValidationError(f"{label} keys must be non-empty strings")
        if not isinstance(variable_counts, Mapping):
            raise TypeError(f"each {label} value must be a mapping")
        checked[key] = _checked_counts(variable_counts, label="distinct")
    return checked


def _checked_frequency_counts(
    values: Mapping[str, Mapping[str, Mapping[BindingValue, int]]],
) -> dict[str, dict[str, dict[tuple[str, str, str | None, str | None], int]]]:
    checked: dict[str, dict[str, dict[tuple[str, str, str | None, str | None], int]]] = {}
    for atom_key, variable_counts in values.items():
        if not isinstance(atom_key, str) or not atom_key.strip():
            raise PlanValidationError("atom frequency keys must be non-empty strings")
        if not isinstance(variable_counts, Mapping):
            raise TypeError("each atom frequency value must be a variable mapping")
        checked_variables: dict[str, dict[tuple[str, str, str | None, str | None], int]] = {}
        for variable, frequencies in variable_counts.items():
            if not isinstance(variable, str) or not variable.strip():
                raise PlanValidationError("frequency variable names must be non-empty strings")
            if not isinstance(frequencies, Mapping):
                raise TypeError("each variable frequency value must be a typed-value mapping")
            if len(frequencies) > MAX_FREQUENCY_VALUES:
                raise PlanValidationError(
                    f"frequency summaries are limited to {MAX_FREQUENCY_VALUES} values per variable"
                )
            checked_values: dict[tuple[str, str, str | None, str | None], int] = {}
            for value, count in frequencies.items():
                if not isinstance(value, BindingValue):
                    raise TypeError("frequency keys must be typed BindingValue objects")
                if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
                    raise PlanValidationError("frequency counts must be positive integers")
                checked_values[value.identity_key] = count
            checked_variables[variable] = checked_values
        checked[atom_key] = checked_variables
    return checked


def _frequency_sha256(
    frequencies: Mapping[tuple[str, str, str | None, str | None], int],
) -> str:
    payload = [
        [kind, value, datatype, language, count]
        for (kind, value, datatype, language), count in sorted(frequencies.items())
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def optimize_conjunction(
    plan: RelationalPlan,
    estimated_rows_by_relation: Mapping[str, int] | None = None,
    *,
    distinct_counts_by_relation_variable: Mapping[str, Mapping[str, int]] | None = None,
    estimated_rows_by_atom: Mapping[str, int] | None = None,
    distinct_counts_by_atom: Mapping[str, Mapping[str, int]] | None = None,
    value_frequencies_by_atom: Mapping[str, Mapping[str, Mapping[BindingValue, int]]] | None = None,
) -> JoinOrderDecision:
    """Prefer connected conjuncts, then use the most specific supplied hints.

    Atom-keyed estimates override relation-keyed fallback hints. An atom key is
    the SHA-256 fingerprint returned by :func:`relation_atom_key`, which
    includes relation, direction, variables, and typed constants. This lets
    repeated predicates with different directions or constants retain their
    separate cardinalities and distinct counts.

    The seed favors atoms connected to the most other atoms, then the smallest
    estimate. Each following step prefers the smallest estimated join result,
    then the most shared variables, then the smallest atom estimate. Missing
    estimates sort after supplied estimates; ties retain source-plan order.
    When complete typed frequencies are supplied for one shared variable, the
    estimate sums matching value-frequency products exactly. Otherwise the
    distinct-count fallback assumes uniform independent values; it cannot model
    overlap or skew, and joint frequencies for multiple shared variables are
    unsupported. This function performs no retrieval or scoring.
    """
    if not isinstance(plan, RelationalPlan):
        raise TypeError("plan must be a RelationalPlan")

    for value, name in (
        (estimated_rows_by_relation, "estimated_rows_by_relation"),
        (estimated_rows_by_atom, "estimated_rows_by_atom"),
        (distinct_counts_by_relation_variable, "distinct_counts_by_relation_variable"),
        (distinct_counts_by_atom, "distinct_counts_by_atom"),
        (value_frequencies_by_atom, "value_frequencies_by_atom"),
    ):
        if value is not None and not isinstance(value, Mapping):
            raise TypeError(f"{name} must be a mapping")

    relation_estimates = _checked_counts(
        estimated_rows_by_relation or {},
        label="estimated row",
    )
    atom_estimates = _checked_counts(
        estimated_rows_by_atom or {},
        label="atom estimated row",
    )
    relation_distinct = _checked_distinct_counts(
        distinct_counts_by_relation_variable or {},
        label="relation distinct-count",
    )
    atom_distinct = _checked_distinct_counts(
        distinct_counts_by_atom or {},
        label="atom distinct-count",
    )
    atom_frequencies = _checked_frequency_counts(value_frequencies_by_atom or {})

    leaves: list[RelationAtom] = []
    _flatten_conjunction(plan.root, leaves)
    atom_keys = [relation_atom_key(atom) for atom in leaves]
    known_atom_keys = set(atom_keys)
    unknown_estimate_keys = set(atom_estimates) - known_atom_keys
    unknown_distinct_keys = set(atom_distinct) - known_atom_keys
    unknown_frequency_keys = set(atom_frequencies) - known_atom_keys
    if unknown_estimate_keys:
        raise PlanValidationError("atom estimates contain keys that are not in the plan")
    if unknown_distinct_keys:
        raise PlanValidationError("atom distinct counts contain keys that are not in the plan")
    if unknown_frequency_keys:
        raise PlanValidationError("atom frequency summaries contain keys that are not in the plan")
    for index, atom in enumerate(leaves):
        unsupported_variables = set(atom_distinct.get(atom_keys[index], {})) - _atom_variables(atom)
        if unsupported_variables:
            raise PlanValidationError("atom distinct counts name variables that the atom does not bind")
        frequency_variables = atom_frequencies.get(atom_keys[index], {})
        unsupported_frequency_variables = set(frequency_variables) - _atom_variables(atom)
        if unsupported_frequency_variables:
            raise PlanValidationError("atom frequency summaries name variables that the atom does not bind")
        atom_row_count = atom_estimates.get(atom_keys[index])
        for variable, frequencies in frequency_variables.items():
            if atom_row_count is None:
                raise PlanValidationError("frequency summaries require an atom-specific row estimate")
            if sum(frequencies.values()) != atom_row_count:
                raise PlanValidationError("frequency counts must sum to the atom row estimate")
            hinted_distinct = atom_distinct.get(atom_keys[index], {}).get(variable)
            if hinted_distinct is not None and hinted_distinct != len(frequencies):
                raise PlanValidationError("frequency value count must match the atom distinct-count hint")
            expected_kind = plan.expected_kind(variable)
            if expected_kind is not None and any(
                identity[0] != expected_kind.value for identity in frequencies
            ):
                raise PlanValidationError("frequency values do not match the variable's expected type")

    variable_sets = [_atom_variables(atom) for atom in leaves]
    degrees = [
        sum(
            bool(variable_sets[index] & variable_sets[other])
            for other in range(len(leaves))
            if other != index
        )
        for index in range(len(leaves))
    ]

    def estimate_for(index: int) -> int | None:
        key = atom_keys[index]
        if key in atom_estimates:
            return atom_estimates[key]
        return relation_estimates.get(leaves[index].relation_id)

    def supplied_distinct_for(index: int) -> dict[str, int]:
        key = atom_keys[index]
        if key in atom_distinct:
            return atom_distinct[key]
        return relation_distinct.get(leaves[index].relation_id, {})

    def frequency_for(index: int) -> dict[str, dict[tuple[str, str, str | None, str | None], int]]:
        return atom_frequencies.get(atom_keys[index], {})

    def distinct_for(index: int) -> dict[str, int]:
        counts = dict(supplied_distinct_for(index))
        counts.update({variable: len(frequencies) for variable, frequencies in frequency_for(index).items()})
        return _cap_distinct_counts(counts, estimate_for(index))

    def seed_selection_key(index: int) -> tuple[int, int, int, int]:
        value = estimate_for(index)
        return (-degrees[index], int(value is None), value if value is not None else 0, index)

    remaining = set(range(len(leaves)))
    first = min(remaining, key=seed_selection_key)
    ordered_indices = [first]
    remaining.remove(first)
    candidate_selection_steps: list[JoinSelectionStepEvidence] = [
        JoinSelectionStepEvidence(
            step_index=0,
            selection_rule="seed_most_connected_then_smallest_atom_row_estimate",
            input_rows_estimate=None,
            candidates=tuple(
                JoinCandidateEvidence(
                    atom_key=atom_keys[index],
                    relation_id=leaves[index].relation_id,
                    source_plan_index=index,
                    atom_variables=tuple(sorted(variable_sets[index])),
                    shared_variables=(),
                    atom_row_estimate=estimate_for(index),
                    estimated_join_rows=estimate_for(index),
                    estimate_mode=None,
                    degree_priority=degrees[index],
                    selection_key=seed_selection_key(index),
                    selected=index == first,
                    frequency_estimate=None,
                )
                for index in sorted(range(len(leaves)))
            ),
        )
    ]
    bound_variables = set(variable_sets[first])
    shared_by_step: list[tuple[str, tuple[str, ...]]] = [(leaves[first].relation_id, ())]
    shared_by_atom_step: list[tuple[str, tuple[str, ...]]] = [(atom_keys[first], ())]
    current_rows_estimate: int | None = estimate_for(first)
    current_distinct = _cap_distinct_counts(distinct_for(first), current_rows_estimate)
    current_frequency: dict[str, dict[tuple[str, str, str | None, str | None], int]] = {
        variable: dict(frequencies)
        for variable, frequencies in frequency_for(first).items()
    }
    frequency_estimates: list[FrequencyEstimateEvidence] = []
    intermediate_estimates: list[tuple[str, int | None]] = [
        (leaves[first].relation_id, current_rows_estimate)
    ]
    intermediate_atom_estimates: list[tuple[str, int | None]] = [
        (atom_keys[first], current_rows_estimate)
    ]
    intermediate_distinct_estimates: list[tuple[str, tuple[tuple[str, int], ...]]] = [
        (atom_keys[first], tuple(sorted(current_distinct.items())))
    ]

    def estimate_join(
        index: int,
        shared: frozenset[str],
    ) -> tuple[
        int | None,
        FrequencyEstimateEvidence,
        dict[str, dict[tuple[str, str, str | None, str | None], int]] | None,
    ]:
        candidate_rows = estimate_for(index)
        left_summary: dict[tuple[str, str, str | None, str | None], int] | None = None
        candidate_summary: dict[tuple[str, str, str | None, str | None], int] | None = None
        if len(shared) == 1:
            variable = next(iter(shared))
            left_summary = current_frequency.get(variable)
            candidate_summary = frequency_for(index).get(variable)

        joined_frequency: dict[str, dict[tuple[str, str, str | None, str | None], int]] | None = None
        matching_value_count: int | None = None
        if current_rows_estimate is None or candidate_rows is None:
            predicted_rows = None
            mode = "unknown_row_estimate"
        elif current_rows_estimate == 0 or candidate_rows == 0:
            predicted_rows = 0
            mode = "zero_input_rows"
        elif (
            len(shared) == 1
            and left_summary is not None
            and candidate_summary is not None
        ):
            variable = next(iter(shared))
            joined_values = {
                identity: left_summary[identity] * candidate_summary[identity]
                for identity in left_summary.keys() & candidate_summary.keys()
            }
            predicted_rows = sum(joined_values.values())
            joined_frequency = {variable: joined_values}
            matching_value_count = len(joined_values)
            mode = "typed_value_frequency"
        elif not shared:
            predicted_rows = current_rows_estimate * candidate_rows
            mode = "cartesian_product"
        else:
            candidate_distinct = distinct_for(index)
            divisors: list[int] = []
            for variable in shared:
                left_count = current_distinct.get(variable)
                right_count = candidate_distinct.get(variable)
                if left_count is None or right_count is None or left_count <= 0 or right_count <= 0:
                    predicted_rows = None
                    break
                divisors.append(max(left_count, right_count))
            else:
                denominator = 1
                for divisor in divisors:
                    denominator *= divisor
                product = current_rows_estimate * candidate_rows
                predicted_rows = max(1, (product + denominator - 1) // denominator)
            mode = "distinct_count_uniform"

        evidence = FrequencyEstimateEvidence(
            atom_key=atom_keys[index],
            shared_variables=tuple(sorted(shared)),
            mode=mode,
            estimated_rows=predicted_rows,
            left_row_count=current_rows_estimate,
            candidate_row_count=candidate_rows,
            left_frequency_value_count=len(left_summary) if left_summary is not None else None,
            candidate_frequency_value_count=len(candidate_summary) if candidate_summary is not None else None,
            matching_frequency_value_count=matching_value_count,
            left_frequency_sha256=_frequency_sha256(left_summary) if left_summary is not None else None,
            candidate_frequency_sha256=(
                _frequency_sha256(candidate_summary) if candidate_summary is not None else None
            ),
        )
        return predicted_rows, evidence, joined_frequency

    while remaining:
        connected = {
            index: variable_sets[index] & bound_variables
            for index in remaining
            if variable_sets[index] & bound_variables
        }
        if connected:
            candidate_estimates = {
                index: estimate_join(index, connected[index])
                for index in connected
            }
            def connected_selection_key(index: int) -> tuple[int, int, int, int, int, int]:
                estimated_rows = candidate_estimates[index][0]
                atom_rows = estimate_for(index)
                return (
                    int(estimated_rows is None),
                    estimated_rows if estimated_rows is not None else 0,
                    -len(connected[index]),
                    int(atom_rows is None),
                    atom_rows if atom_rows is not None else 0,
                    index,
                )

            selected = min(connected, key=connected_selection_key)
            candidate_selection_steps.append(
                JoinSelectionStepEvidence(
                    step_index=len(candidate_selection_steps),
                    selection_rule=(
                        "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate"
                    ),
                    input_rows_estimate=current_rows_estimate,
                    candidates=tuple(
                        JoinCandidateEvidence(
                            atom_key=atom_keys[index],
                            relation_id=leaves[index].relation_id,
                            source_plan_index=index,
                            atom_variables=tuple(sorted(variable_sets[index])),
                            shared_variables=tuple(sorted(connected[index])),
                            atom_row_estimate=estimate_for(index),
                            estimated_join_rows=candidate_estimates[index][0],
                            estimate_mode=candidate_estimates[index][1].mode,
                            degree_priority=degrees[index],
                            selection_key=connected_selection_key(index),
                            selected=index == selected,
                            frequency_estimate=candidate_estimates[index][1],
                        )
                        for index in sorted(connected)
                    ),
                )
            )
        else:
            remaining_degree = {
                index: sum(
                    bool(variable_sets[index] & variable_sets[other])
                    for other in remaining
                    if other != index
                )
                for index in remaining
            }
            candidate_estimates = {
                index: estimate_join(index, frozenset())
                for index in remaining
            }

            def disconnected_selection_key(index: int) -> tuple[int, int, int, int]:
                atom_rows = estimate_for(index)
                return (
                    -remaining_degree[index],
                    int(atom_rows is None),
                    atom_rows if atom_rows is not None else 0,
                    index,
                )

            selected = min(remaining, key=disconnected_selection_key)
            candidate_selection_steps.append(
                JoinSelectionStepEvidence(
                    step_index=len(candidate_selection_steps),
                    selection_rule=(
                        "disconnected_most_connected_remaining_then_smallest_atom_row_estimate"
                    ),
                    input_rows_estimate=current_rows_estimate,
                    candidates=tuple(
                        JoinCandidateEvidence(
                            atom_key=atom_keys[index],
                            relation_id=leaves[index].relation_id,
                            source_plan_index=index,
                            atom_variables=tuple(sorted(variable_sets[index])),
                            shared_variables=(),
                            atom_row_estimate=estimate_for(index),
                            estimated_join_rows=candidate_estimates[index][0],
                            estimate_mode=candidate_estimates[index][1].mode,
                            degree_priority=remaining_degree[index],
                            selection_key=disconnected_selection_key(index),
                            selected=index == selected,
                            frequency_estimate=candidate_estimates[index][1],
                        )
                        for index in sorted(remaining)
                    ),
                )
            )
        ordered_indices.append(selected)
        remaining.remove(selected)
        shared = tuple(sorted(variable_sets[selected] & bound_variables))
        shared_by_step.append((leaves[selected].relation_id, shared))
        shared_by_atom_step.append((atom_keys[selected], shared))
        previous_rows_estimate = current_rows_estimate
        current_rows_estimate, frequency_evidence, joined_frequency = candidate_estimates[selected]
        frequency_estimates.append(frequency_evidence)
        intermediate_estimates.append((leaves[selected].relation_id, current_rows_estimate))
        intermediate_atom_estimates.append((atom_keys[selected], current_rows_estimate))
        for variable, count in distinct_for(selected).items():
            if variable in current_distinct:
                current_distinct[variable] = min(current_distinct[variable], count)
            else:
                current_distinct[variable] = count
        if len(shared) == 1 and joined_frequency is not None:
            current_frequency = joined_frequency
            shared_variable = shared[0]
            current_distinct[shared_variable] = len(joined_frequency[shared_variable])
        elif not shared and previous_rows_estimate is not None and estimate_for(selected) is not None:
            if current_rows_estimate == 0:
                current_frequency = {}
            else:
                current_frequency = {
                    variable: {
                        identity: count * estimate_for(selected)
                        for identity, count in frequencies.items()
                    }
                    for variable, frequencies in current_frequency.items()
                }
                current_frequency.update({
                    variable: {
                        identity: count * previous_rows_estimate
                        for identity, count in frequencies.items()
                    }
                    for variable, frequencies in frequency_for(selected).items()
                })
        else:
            current_frequency = {}
        current_distinct = _cap_distinct_counts(current_distinct, current_rows_estimate)
        intermediate_distinct_estimates.append(
            (atom_keys[selected], tuple(sorted(current_distinct.items())))
        )
        bound_variables.update(variable_sets[selected])

    ordered = [leaves[index] for index in ordered_indices]
    root: PlanNode = ordered[0]
    for atom in ordered[1:]:
        root = And(root, atom)

    optimized = RelationalPlan(root, plan.answer)
    order = tuple(atom.relation_id for atom in ordered)
    ordered_keys = tuple(atom_keys[index] for index in ordered_indices)
    used_estimates = tuple(
        (relation_id, relation_estimates.get(relation_id))
        for relation_id in dict.fromkeys(order)
    )
    used_distinct_counts = tuple(
        (
            relation_id,
            tuple(sorted(relation_distinct.get(relation_id, {}).items())),
        )
        for relation_id in dict.fromkeys(order)
        if relation_id in relation_distinct
    )
    used_atom_estimates = tuple(
        (atom_keys[index], estimate_for(index))
        for index in ordered_indices
    )
    used_atom_distinct_counts = tuple(
        (atom_keys[index], tuple(sorted(supplied_distinct_for(index).items())))
        for index in ordered_indices
        if supplied_distinct_for(index)
    )
    return JoinOrderDecision(
        plan=optimized,
        original_relation_ids=tuple(atom.relation_id for atom in leaves),
        planned_relation_ids=order,
        estimate_by_relation=used_estimates,
        shared_variables_by_step=tuple(shared_by_step),
        distinct_counts_by_relation_variable=used_distinct_counts,
        estimated_intermediate_rows_by_step=tuple(intermediate_estimates),
        original_atom_keys=tuple(atom_keys),
        planned_atom_keys=ordered_keys,
        estimate_by_atom=used_atom_estimates,
        distinct_counts_by_atom=used_atom_distinct_counts,
        shared_variables_by_atom_step=tuple(shared_by_atom_step),
        estimated_intermediate_rows_by_atom=tuple(intermediate_atom_estimates),
        estimated_distinct_counts_by_atom_step=tuple(intermediate_distinct_estimates),
        frequency_estimates_by_atom_step=tuple(frequency_estimates),
        candidate_selection_by_step=tuple(candidate_selection_steps),
    )
