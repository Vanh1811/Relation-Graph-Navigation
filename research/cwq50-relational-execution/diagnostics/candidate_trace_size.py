"""Measure synthetic planner-candidate trace size and validation cost."""

from __future__ import annotations

import json
import platform
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from diagnostics.trace_contract import TraceRecorder
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.planner import optimize_conjunction


PLAN_SIZES = (4, 8, 16, 32, 64)
PLAN_SHAPES = ("chain", "star", "disconnected")
VALIDATION_REPEATS = 7


def _synthetic_plan(shape: str, atom_count: int) -> tuple[RelationalPlan, dict[str, int], dict[str, dict[str, int]]]:
    atoms = []
    for index in range(atom_count):
        if shape == "chain":
            left_name, right_name = f"v{index}", f"v{index + 1}"
        elif shape == "star":
            left_name, right_name = "v0", f"v{index + 1}"
        elif shape == "disconnected":
            pair_index = index // 2
            left_name, right_name = f"p{pair_index}_a", f"p{pair_index}_b"
        else:
            raise ValueError(f"unsupported synthetic plan shape: {shape}")
        atoms.append(
            RelationAtom(
                Variable(left_name),
                f"rel.{shape}.{index:03d}",
                Variable(right_name),
            )
        )

    root = atoms[0]
    for atom in atoms[1:]:
        root = And(root, atom)
    answer_name = "v0" if shape != "disconnected" else "p0_a"
    plan = RelationalPlan(root, Variable(answer_name))
    row_hints = {atom.relation_id: 10 for atom in atoms}
    distinct_hints = {
        atom.relation_id: {term.name: 5 for term in (atom.left, atom.right)}
        for atom in atoms
    }
    return plan, row_hints, distinct_hints


def _compact_candidate_event(event: dict[str, object]) -> dict[str, object]:
    """Reference source-atom metadata once and retain all per-step candidate data."""
    steps = event["candidate_selection_by_step"]
    assert isinstance(steps, list)
    seed_candidates = steps[0]["candidates"]
    source_atoms = [
        [
            candidate["source_plan_index"],
            candidate["atom_key"],
            candidate["relation_id"],
            candidate["atom_variables"],
            candidate["atom_row_estimate"],
        ]
        for candidate in seed_candidates
    ]
    compact_steps = []
    for step in steps:
        compact_candidates = []
        for candidate in step["candidates"]:
            frequency = candidate["frequency_estimate"]
            compact_frequency = None if frequency is None else [
                frequency["left_frequency_value_count"],
                frequency["candidate_frequency_value_count"],
                frequency["matching_frequency_value_count"],
                frequency["left_frequency_sha256"],
                frequency["candidate_frequency_sha256"],
            ]
            compact_candidates.append([
                candidate["source_plan_index"],
                candidate["shared_variables"],
                candidate["estimated_join_rows"],
                candidate["estimate_mode"],
                candidate["degree_priority"],
                candidate["selection_key"],
                candidate["selected"],
                compact_frequency,
            ])
        compact_steps.append([
            step["step_index"],
            step["selection_rule"],
            step["input_rows_estimate"],
            compact_candidates,
        ])
    return {
        "source_component": event["source_component"],
        "source_atoms": source_atoms,
        "steps": compact_steps,
        "relation_order": event["relation_order"],
        "atom_order": event["atom_order"],
    }


def _expand_compact_candidate_event(compact: dict[str, object]) -> dict[str, object]:
    """Reconstruct the readable event so the compact projection can be checked."""
    source_atoms = {
        item[0]: {
            "source_plan_index": item[0],
            "atom_key": item[1],
            "relation_id": item[2],
            "atom_variables": item[3],
            "atom_row_estimate": item[4],
        }
        for item in compact["source_atoms"]
    }
    expanded_steps = []
    for step_index, rule, input_rows, candidates in compact["steps"]:
        expanded_candidates = []
        for (
            source_index,
            shared_variables,
            estimated_rows,
            estimate_mode,
            degree_priority,
            selection_key,
            selected,
            compact_frequency,
        ) in candidates:
            source_atom = source_atoms[source_index]
            frequency = None
            if compact_frequency is not None:
                (
                    left_count,
                    candidate_count,
                    matching_count,
                    left_digest,
                    candidate_digest,
                ) = compact_frequency
                frequency = {
                    "atom_key": source_atom["atom_key"],
                    "shared_variables": shared_variables,
                    "mode": estimate_mode,
                    "estimated_rows": estimated_rows,
                    "left_row_count": input_rows,
                    "candidate_row_count": source_atom["atom_row_estimate"],
                    "left_frequency_value_count": left_count,
                    "candidate_frequency_value_count": candidate_count,
                    "matching_frequency_value_count": matching_count,
                    "left_frequency_sha256": left_digest,
                    "candidate_frequency_sha256": candidate_digest,
                }
            expanded_candidates.append({
                **source_atom,
                "shared_variables": shared_variables,
                "estimated_join_rows": estimated_rows,
                "estimate_mode": estimate_mode,
                "degree_priority": degree_priority,
                "selection_key": selection_key,
                "selected": selected,
                "frequency_estimate": frequency,
            })
        expanded_steps.append({
            "step_index": step_index,
            "selection_rule": rule,
            "input_rows_estimate": input_rows,
            "candidates": expanded_candidates,
        })
    return {
        "source_component": compact["source_component"],
        "candidate_selection_by_step": expanded_steps,
        "relation_order": compact["relation_order"],
        "atom_order": compact["atom_order"],
    }


def _measure(shape: str, atom_count: int) -> tuple[int, int, int, float]:
    plan, row_hints, distinct_hints = _synthetic_plan(shape, atom_count)
    decision = optimize_conjunction(
        plan,
        row_hints,
        distinct_counts_by_relation_variable=distinct_hints,
    )
    payload = {
        "source_component": "relational_planner",
        "candidate_selection_by_step": [
            step.to_dict() for step in decision.candidate_selection_by_step
        ],
        "relation_order": list(decision.planned_relation_ids),
        "atom_order": list(decision.planned_atom_keys),
    }
    compact_payload = _compact_candidate_event(payload)
    if _expand_compact_candidate_event(compact_payload) != payload:
        raise RuntimeError(f"compact projection lost trace evidence for {shape}/{atom_count}")
    recorder = TraceRecorder(
        dataset="synthetic_planner_size",
        question_id=f"{shape}-{atom_count}",
        cohort_hash="a" * 64,
        method="typed_relational_executor",
        run_id=f"measure-{shape}-{atom_count}",
        config_hash="b" * 64,
        clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    recorder.emit("plan_decision", **payload)
    recorder.finish(terminal_status="complete")
    if recorder.validate():
        raise RuntimeError(f"generated {shape}/{atom_count} trace failed validation")

    event = recorder.events[1]
    event_bytes = len(
        json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    compact_event = {
        key: value
        for key, value in event.items()
        if key not in {
            "source_component",
            "candidate_selection_by_step",
            "relation_order",
            "atom_order",
        }
    }
    compact_event["candidate_selection_compact"] = compact_payload
    compact_bytes = len(
        json.dumps(compact_event, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    candidate_count = sum(
        len(step.candidates) for step in decision.candidate_selection_by_step
    )
    validation_ms = []
    for _ in range(VALIDATION_REPEATS):
        started = time.perf_counter_ns()
        if recorder.validate():
            raise RuntimeError(f"generated {shape}/{atom_count} trace stopped validating")
        validation_ms.append((time.perf_counter_ns() - started) / 1_000_000)
    return candidate_count, event_bytes, compact_bytes, statistics.median(validation_ms)


def main() -> None:
    print(f"python={platform.python_version()} platform={platform.platform()}")
    print("shape,atoms,steps,candidates,decision_bytes,compact_bytes,compact_reduction_pct,validation_median_ms")
    for shape in PLAN_SHAPES:
        for atom_count in PLAN_SIZES:
            candidates, event_bytes, compact_bytes, validation_ms = _measure(shape, atom_count)
            reduction_pct = 100 * (event_bytes - compact_bytes) / event_bytes
            print(
                f"{shape},{atom_count},{atom_count},{candidates},{event_bytes},{compact_bytes},"
                f"{reduction_pct:.1f},{validation_ms:.3f}"
            )

    demo_path = Path(__file__).resolve().parents[1] / "web" / "relational-demo.json"
    if demo_path.exists():
        demo = json.loads(demo_path.read_text(encoding="utf-8"))
        decision_events = [
            event
            for scenario in demo["scenarios"]
            for event in scenario["trace"]
            if event["event_type"] == "plan_decision"
            and "candidate_selection_by_step" in event
        ]
        largest = max(
            (
                len(json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")),
                scenario["id"],
            )
            for scenario in demo["scenarios"]
            for event in scenario["trace"]
            if event["event_type"] == "plan_decision"
            and "candidate_selection_by_step" in event
        )
        print(
            "demo,"
            f"scenarios={len(demo['scenarios'])},"
            f"plan_decision_events={len(decision_events)},"
            f"file_bytes={demo_path.stat().st_size},"
            f"largest_event_bytes={largest[0]},"
            f"largest_scenario={largest[1]}"
        )


if __name__ == "__main__":
    main()
