"""Gold-free operator coverage audit for the frozen CWQ-50 projection.

This is a reproducible structural review, not a semantic parser or plan
generator. Every row is marked as ungrounded and not planned until a verified
relation catalog or valid gold-free relation-discovery result is available.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence

from evaluation import cwq50_harness as harness


EXPECTED_INPUT_SHA256 = "cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba"
EXPECTED_QUESTION_COUNT = 50
_INPUT_KEYS = {"schema", "question_id", "question_text", "topic_entity_ids"}
_IMPLEMENTED_COMPARISON_OPERATORS = {"numeric_comparison", "date_comparison"}
_STILL_UNSUPPORTED_OPERATORS = {
    "temporal_superlative", "superlative_max", "superlative_min", "temporal_interval_overlap",
}
_COMPARISON_RATIONALES = {
    1: "The requested tvrage_id threshold requires a numeric > comparison.",
    5: "The tvrage_id threshold requires a numeric > comparison.",
    6: "The residence/city result is filtered by GNIS feature ID < 1662328.",
    7: "The film/runtime condition requires a numeric < comparison.",
    9: "The opening date must be after 1966.",
    10: "College candidates in a city are filtered by undergraduate enrollment < 10102.",
    17: "The venue must satisfy opening date > 1975.",
    20: "The tenure must be before February 1841.",
    23: "The position end date must be after 18 January 1940.",
    25: "The directed film must have released before the supplied date.",
    26: "The Adam Sandler film set is filtered by release date before the supplied date.",
    27: "The World Series event must occur after the supplied date.",
    29: "The Cubs home stadium must have capacity < 41159.",
    32: "The university must have postgraduate enrollment > 9153.",
    39: "The attended college is filtered by undergraduate enrollment > 14872.",
    43: "The attended university is filtered by postgraduate enrollment < 3708.",
    49: "The hotel opening date must be before 1982.",
}


class CoverageInputError(ValueError):
    """The frozen gold-free projection is malformed or has changed."""


@dataclass(frozen=True, slots=True)
class QuestionReview:
    classification: str
    required_operations: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        if self.classification not in {"supported", "unsupported", "uncertain"}:
            raise ValueError("classification must be supported, unsupported, or uncertain")
        if not self.required_operations or any(not item for item in self.required_operations):
            raise ValueError("each review needs at least one required operation")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("each review needs a rationale")


@dataclass(frozen=True, slots=True)
class CoverageRecord:
    ordinal: int
    question_id: str
    question_text: str
    topic_entity_ids: tuple[str, ...]
    classification: str
    required_operations: tuple[str, ...]
    rationale: str
    relation_grounding: str = "unavailable"
    plan_status: str = "not_generated"


def _review(classification: str, operations: str, rationale: str) -> QuestionReview:
    return QuestionReview(classification, tuple(part.strip() for part in operations.split(";")), rationale)


# Manual, question-level structural review against the actual question text.
# Ordinals are safe keys here because the full projection byte hash and row
# order are verified before these annotations are joined to question IDs.
_REVIEWS: Mapping[int, QuestionReview] = {
    1: _review("unsupported", "relation_path; numeric_comparison", "The requested tvrage_id threshold requires >, which the typed plan and executor do not implement."),
    2: _review("unsupported", "child_relation; temporal_superlative", "Selecting the child who died last requires a max over death dates."),
    3: _review("supported", "multi_anchor_conjunction; shared_variable_join", "The team played for must join to the team identified by the mascot anchor; this is a conjunction of relation atoms."),
    4: _review("uncertain", "conjunction; temporal_interval_membership", "The office-start date is explicit, but interpreting 'President during WW2' requires interval semantics or a verified pre-composed relation."),
    5: _review("unsupported", "relation_path; numeric_comparison", "The tvrage_id threshold requires >."),
    6: _review("unsupported", "relation_path; numeric_comparison", "The residence/city result is filtered by GNIS feature ID < 1662328."),
    7: _review("unsupported", "relation_path; numeric_comparison", "The film/runtime condition requires a numeric < comparison."),
    8: _review("supported", "multi_hop_path", "The question asks for a leader reached through the country containing the anchored province."),
    9: _review("unsupported", "relation_path; date_comparison", "The opening date must be after 1966."),
    10: _review("unsupported", "multi_hop_path; numeric_comparison", "College candidates in a city are filtered by undergraduate enrollment < 10102."),
    11: _review("unsupported", "type_or_region_constraint; superlative_max", "Choosing the country with the largest army requires argmax over army size."),
    12: _review("supported", "single_relation", "Given the topic entity as the image subject, 'play for' is a relation lookup; entity identity and predicate still need verification."),
    13: _review("unsupported", "film_relation; temporal_superlative", "The latest release among films starring Tupac requires max over release dates."),
    14: _review("supported", "multi_anchor_conjunction; shared_variable_join", "A China trade partner is joined with the country identified through the Lao Kip currency anchor."),
    15: _review("uncertain", "conjunction; temporal_interval_membership", "The position start date is stated, but presidential service during WWII requires temporal interval semantics or a verified pre-composed relation."),
    16: _review("unsupported", "war_involvement_relation; temporal_superlative", "The war with the latest end date requires argmax over end dates."),
    17: _review("unsupported", "team_venue_path; date_comparison", "The venue must satisfy opening date > 1975."),
    18: _review("unsupported", "film_relation; temporal_superlative", "The Adam Sandler film with earliest release requires argmin over release dates."),
    19: _review("unsupported", "film_relation; temporal_superlative", "The most recent movie requires max over release dates."),
    20: _review("unsupported", "editorial_tenure_relation; date_comparison", "The tenure must be before February 1841, requiring a temporal comparison."),
    21: _review("supported", "multi_hop_path; literal_equality", "Trade partners are filtered by an exact ISO alpha-3 code value; typed constants support equality structurally."),
    22: _review("supported", "multi_anchor_conjunction; shared_variable_join", "The China trade-partner path must intersect the country-of-birth path from Jemaine Clement."),
    23: _review("unsupported", "president_constraint; date_comparison", "The position end date must be after 18 January 1940."),
    24: _review("supported", "multi_hop_path; literal_equality", "A country is constrained by an exact ISO alpha-3 value and a China trade relation."),
    25: _review("unsupported", "director_relation; date_comparison", "The directed film must have released before the supplied date."),
    26: _review("unsupported", "film_relation; date_comparison", "The Adam Sandler film set is filtered by release date before the supplied date."),
    27: _review("unsupported", "event_relation; date_comparison", "The World Series event must occur after the supplied date."),
    28: _review("supported", "multi_hop_path; literal_equality", "A Turkey trade relation is combined with exact equality on calling code 355."),
    29: _review("unsupported", "stadium_relation; numeric_comparison", "The Cubs home stadium must have capacity < 41159."),
    30: _review("supported", "multi_hop_path", "The team identified by the Fredbird mascot is joined to its home field."),
    31: _review("unsupported", "school_attendance_path; superlative_max", "Selecting the attended university with the most undergraduates requires argmax."),
    32: _review("unsupported", "university_attendance_path; numeric_comparison", "The university must have postgraduate enrollment > 9153."),
    33: _review("unsupported", "university_attendance_path; superlative_min", "Selecting the attended university with the fewest undergraduates requires argmin."),
    34: _review("unsupported", "residence_path; superlative_max", "The largest GNIS feature ID requires argmax over the identifier values."),
    35: _review("supported", "multi_anchor_conjunction; equality_constraint", "A China trade-partner candidate is constrained by its GMT time-zone relation."),
    36: _review("supported", "multi_anchor_conjunction; shared_variable_join", "The Turkey trade-partner candidates must intersect entities exporting to Greece."),
    37: _review("supported", "residence_path; typed_literal_equality", "The residence result is filtered by exact equality to a decimal literal, which typed atoms can express."),
    38: _review("unsupported", "residence_path; superlative_min", "The smallest population requires argmin over population values."),
    39: _review("unsupported", "university_attendance_path; numeric_comparison", "The attended college is filtered by undergraduate enrollment > 14872."),
    40: _review("unsupported", "border_relation; superlative_max", "The German border-country candidates are ranked by calling code; argmax is unavailable."),
    41: _review("unsupported", "president_constraint; temporal_superlative", "The earliest president during WWII requires temporal qualification and argmin."),
    42: _review("uncertain", "multi_anchor_conjunction; temporal_interval_membership", "The film-contributor relation can be joined, but 'was president during WW2' requires temporal interval semantics and the intended person-role relation is unclear."),
    43: _review("unsupported", "university_attendance_path; numeric_comparison", "The attended university is filtered by postgraduate enrollment < 3708."),
    44: _review("unsupported", "language_constraint; superlative_max", "The country set must be filtered by Portuguese and ranked by largest calling code."),
    45: _review("supported", "single_relation; residence_relation", "With the image subject supplied as a topic entity, the structural request is one residence/home relation; the exact predicate meaning still needs grounding."),
    46: _review("uncertain", "prime_minister_path; coordinated_export_constraints", "The wording 'major exports of coffee and tea' does not establish whether both commodities constrain one country or a pre-composed export relation."),
    47: _review("unsupported", "school_attendance_path; temporal_superlative", "Selecting the attended school with the latest founding date requires argmax."),
    48: _review("unsupported", "president_and_war_constraints; temporal_interval_overlap", "'In office while at war' requires interval overlap between presidential tenure and war dates."),
    49: _review("unsupported", "hotel_relation; date_comparison", "The hotel opening date must be before 1982."),
    50: _review("supported", "multi_anchor_conjunction; shared_variable_join", "The team Nate Robinson played for must join to the team identified by the Rocky mascot anchor."),
}


def validate_projection_record(record: object, ordinal: int) -> dict[str, object]:
    if not isinstance(record, dict):
        raise CoverageInputError(f"projection row {ordinal} must be an object")
    if set(record) != _INPUT_KEYS:
        extra = sorted(set(record) - _INPUT_KEYS)
        missing = sorted(_INPUT_KEYS - set(record))
        raise CoverageInputError(
            f"projection row {ordinal} fields mismatch; missing={missing}, extra={extra}"
        )
    if record["schema"] != harness.PLAN_INPUT_SCHEMA:
        raise CoverageInputError(f"projection row {ordinal} has an unsupported schema")
    for field in ("question_id", "question_text"):
        value = record[field]
        if not isinstance(value, str) or not value.strip():
            raise CoverageInputError(f"projection row {ordinal} needs non-empty {field}")
    topics = record["topic_entity_ids"]
    if (
        not isinstance(topics, list)
        or not topics
        or any(not isinstance(topic, str) or not topic.strip() for topic in topics)
    ):
        raise CoverageInputError(f"projection row {ordinal} has invalid topic_entity_ids")
    return record


def load_question_coverage(path: str | Path) -> tuple[CoverageRecord, ...]:
    raw = Path(path).read_bytes()
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if actual_sha256 != EXPECTED_INPUT_SHA256:
        raise CoverageInputError(
            f"gold-free projection SHA-256 mismatch: expected {EXPECTED_INPUT_SHA256}, got {actual_sha256}"
        )
    try:
        decoded = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CoverageInputError("gold-free projection must be UTF-8 JSONL") from exc
    if len(decoded) != EXPECTED_QUESTION_COUNT:
        raise CoverageInputError(f"expected {EXPECTED_QUESTION_COUNT} projection rows, got {len(decoded)}")

    records: list[CoverageRecord] = []
    seen_ids: set[str] = set()
    for ordinal, raw_record in enumerate(decoded, start=1):
        record = validate_projection_record(raw_record, ordinal)
        question_id = record["question_id"]
        if question_id in seen_ids:
            raise CoverageInputError(f"duplicate question_id at projection row {ordinal}")
        seen_ids.add(question_id)
        review = _REVIEWS.get(ordinal)
        if review is None:
            raise CoverageInputError(f"projection row {ordinal} lacks a manual operator review")
        classification = review.classification
        rationale = review.rationale
        required_set = set(review.required_operations)
        if (
            classification == "unsupported"
            and ordinal in _COMPARISON_RATIONALES
            and required_set & _IMPLEMENTED_COMPARISON_OPERATORS
            and not required_set & _STILL_UNSUPPORTED_OPERATORS
        ):
            classification = "supported"
            rationale = (
                f"Typed numeric/date comparison is now representable. {_COMPARISON_RATIONALES[ordinal]} "
                "Predicate identity, direction, source literal datatype, and plan correctness still require grounding."
            )
        records.append(
            CoverageRecord(
                ordinal=ordinal,
                question_id=question_id,
                question_text=record["question_text"],
                topic_entity_ids=tuple(record["topic_entity_ids"]),
                classification=classification,
                required_operations=review.required_operations,
                rationale=rationale,
            )
        )
    return tuple(records)


def render_markdown(records: Sequence[CoverageRecord]) -> str:
    counts = {label: sum(row.classification == label for row in records) for label in ("supported", "unsupported", "uncertain")}
    missing_operator_counts = Counter(
        operation
        for row in records
        if row.classification == "unsupported"
        for operation in row.required_operations
        if operation in _STILL_UNSUPPORTED_OPERATORS
    )
    if len(records) != EXPECTED_QUESTION_COUNT or sum(counts.values()) != EXPECTED_QUESTION_COUNT:
        raise CoverageInputError("coverage report must include exactly 50 reviewed questions")
    lines = [
        "# CWQ-50 Real Planning Coverage",
        "",
        "**Status: `PARTIALLY_READY`.** This report reviews only the verified gold-free question/topic projection. It classifies structural operator representability, not semantic correctness or plan validity. No real typed plan was generated for any question, and no question has verified relation grounding.",
        "",
        "## Input and scope",
        "",
        f"- Projection: `data/cwq50_gold_free_plan_inputs.jsonl` (SHA-256 `{EXPECTED_INPUT_SHA256}`), {len(records)} questions in frozen projection order.",
        "- The report reads only schema, question ID, question text, and topic entity IDs. It does not load a gold manifest, answers, reference SPARQL, labels, predictions, or holdouts.",
        "- Classifications describe the operation apparent from wording. `supported` means the typed operator shape is representable; it does not mean the relation, direction, answer type, or plan is correct. Every row has `relation_grounding=unavailable` and `plan_status=not_generated`.",
        "",
        "## What the current representation supports",
        "",
        "- A typed directed relation atom with variables, constants, and optional expected value kinds; nested `AND`; and `OR` branches with compatible variable schemas.",
        "- The executor evaluates natural joins on shared variable names and branch unions. The conjunction optimizer and fused-query path accept conjunctions only; they do not rewrite across `OR`.",
        "- Typed `Compare` filters support `<`, `<=`, `=`, `!=`, `>=`, and `>` over XML Schema integer/decimal values, timezone-free `xsd:date`, and positive four-digit `xsd:gYear`. Numeric integer/decimal values compare exactly; implicit cross-family coercion is rejected.",
        "- A type restriction can be expressed as a relation atom or expected variable kind, but there is no dedicated type-filter node and no relation catalog in this checkout to ground a Freebase type predicate.",
        "- `COUNT`, aggregation, `ORDER BY`/top-k, argmin/argmax superlatives, negation, interval-overlap, timezone-bearing dates, `xsd:dateTime`, and floating-point numeric datatypes remain unsupported.",
        "",
        "## Structural coverage totals",
        "",
        "| Audit point | Representable | Unsupported | Uncertain | Interpretation |",
        "|---|---:|---:|---:|---|",
        "| Before typed comparisons | 14 | 32 | 4 | Frozen audit at the prior plan schema. |",
        f"| After typed comparisons | {counts['supported']} | {counts['unsupported']} | {counts['uncertain']} | Structural operator-shape count only; **0 grounded plans**. |",
        "",
        "Before the extension, missing comparison filters were the largest family (9 numeric + 8 date questions = 17), ahead of superlative selection (14) and interval overlap (1). This is why the comparison node was prioritized.",
        "",
        "| Classification | Questions | Meaning |",
        "|---|---:|---|",
        f"| Supported | {counts['supported']} | Required operator shape is present; relation grounding and executable-plan correctness remain unverified. |",
        f"| Unsupported | {counts['unsupported']} | Wording clearly requires an operator absent from the typed plan/executor. |",
        f"| Uncertain | {counts['uncertain']} | Wording or temporal/entity semantics do not establish a safe plan shape without additional evidence. |",
        "",
        "## Remaining missing-operator frequency",
        "",
        "Frequencies below count question-level labels in the unsupported portion of this 50-question audit. A question may require more than one missing operator; counts are not accuracy or dataset performance.",
        "",
        "| Missing operator family (ranked) | Questions |",
        "|---|---:|",
        f"| Superlative selection (date max/min, argmax/argmin) | {sum(missing_operator_counts.get(operator, 0) for operator in ('temporal_superlative', 'superlative_max', 'superlative_min'))} |",
        f"| Temporal interval overlap | {missing_operator_counts.get('temporal_interval_overlap', 0)} |",
        "",
        "Superlative labels break down as: `temporal_superlative` = "
        f"{missing_operator_counts.get('temporal_superlative', 0)}, `superlative_max` = {missing_operator_counts.get('superlative_max', 0)}, "
        f"`superlative_min` = {missing_operator_counts.get('superlative_min', 0)}.",
        "",
        "## Question-level review",
        "",
        "| # | Frozen question ID | Topic IDs | Gold-free question text | Required operations | Class | Plan / grounding status and rationale |",
        "|---:|---|---|---|---|---|---|",
    ]
    for row in records:
        text = " ".join(row.question_text.split()).replace("|", "\\|")
        topics = ", ".join(row.topic_entity_ids)
        operations = ", ".join(row.required_operations)
        rationale = f"not generated; relation grounding unavailable. {row.rationale}"
        lines.append(
            f"| {row.ordinal:02d} | `{row.question_id}` | `{topics}` | {text} | {operations} | **{row.classification}** | {rationale} |"
        )
    lines.extend(
        [
            "",
            "## Relation discovery and planner audit",
            "",
            "`evaluation/plan_generation.py` is a gold-free injected-builder boundary: it passes only question ID, question text, and topic IDs, then pins builder/config/input/plan hashes. Its input constructor validates the exact projection schema and rejects extra answer-bearing fields; tests exercise real question rows without invoking a model or planner. It is not itself a semantic planner and does not verify that a `relation_id` exists in Freebase. `RelationalPlan.RelationAtom` accepts any non-empty relation ID.",
            "",
            "The in-worktree `integrations/cor_relational.py` compiles an already selected CoR `Relation` chain and terminal constraints into typed atoms, preserving `Relation.left` as forward/reverse direction, and now offers a typed comparison wrapper. `evaluation/relation_grounding.py` captures and replays discovery evidence, verifies the exact question/input hash, query and normalized response bytes, directional candidate membership, snapshot consistency, and selected plan predicates before marking a plan grounded. These paths use mock evidence only; no real candidates have been captured. A read-only source review was completed from the sibling Iteration 41 archive at `/Users/vietanh/Desktop/fyp/Chain-of-Relations-cwq50-relational-execution/research/cwq50-relational-execution/snapshots/iter41_checkpoint_a/source`; only source code and its source manifest were read. Manifest SHA-256: `4e48ac04d68a1712e579948631375e1f60f1c02b12343285f701445d3f0790e2`.",
            "",
            "Archived code hashes and findings: CoR orchestrator `methods/cor/agent.py` `2dc2ae3aedb148d792cd26a877b0ec88550406db91235fc55c55cdfba81c973c`; candidate discovery `tools/relation_search.py` `eb94fcec018f6046d09ca5ba22e6191710dd3d18a9e134128f345fa84faf03c`; candidate parser `tools/relation_prune.py` `6589817f5e46f74f1485a2bd9389b761ed3e8f7f28cfc1abc64dd09e244f8c2d`; TGAR router `methods/adaptive_v1_1_3/router.py` `e25b16fc7d8e5d91caf7c5ed4684525454237d416a1eece5145b1946dccf8a7e`; branch executor `methods/branch_v1/agent.py` `c8be9c07eb8ab67f94354bd7c9bef7cc345fc883f78f0d2157e0e799d4f89273`; adaptive wrapper `methods/adaptive_v1_1_3/agent.py` `a08ea8bff8b30dab4df433914469567518b6d36022d48bbc7e37c65c07e47617`.",
            "CoR `relation_search` queries both directions from the current path endpoint, filters candidates, and returns separate head/tail candidate lists. CoR `relation_prune` asks an LLM to select from those candidates and maps candidate membership back to direction; if one predicate is in both sets, the parser chooses head first. TGAR validates abstract branch roots and constraint summaries but names no predicates; BranchV1 then runs CoR per branch and intersects answer candidates. These components can be reused algorithmically, but the archive contains source only, not a verified relation catalog or gold-free per-question candidate/selection records. Relation discovery requires KG queries; relation pruning and TGAR routing require model output. Neither was invoked, and the active environment cannot import the archived `chain_of_relations` package.",
            "Accordingly, no relation IDs are proposed and no question is claimed to have a correct executable plan. The new artifact interface can verify that selected predicate/direction pairs occur in complete captured discovery evidence, but the current 50-question cohort has no real discovery artifacts. Numeric/date comparisons now have an explicit typed `Compare` node; aggregation, superlatives, and interval semantics remain separate unsupported operators and must not be approximated as conjunctions.",
            "",
            "## Decision and next evidence",
            "",
            f"Overall readiness is `PARTIALLY_READY`: {counts['supported']} questions have an operator shape expressible in principle, {counts['uncertain']} remain structurally uncertain, and {counts['unsupported']} require unsupported operators. The extension accounts for 17 newly representable numeric/date-comparison questions; structural coverage rises from 14 to {counts['supported']}. None has a grounded plan. A small execution pilot still requires verified predicates/directions and an enforceable live transport; endpoint, snapshot, and spend remain unknown.",
            "",
            "The existing SPARQL adapter is a renderer/parser around an injected query executor or backend; it does not own endpoint allowlists, HTTP timeouts, redirects, or retry policy. `evaluation/cwq50_runner.py` deliberately accepts only an `offline_mock_only` service. `evaluation/gated_sparql_transport.py` now implements a disabled-by-default guard contract with exact endpoint allowlisting, pre-dispatch attempt/spend reservations, timeout/wall/query/response caps, redirect rejection, retry accounting, and traceable failures. It accepts only injected clients marked `offline_test_only`; no production HTTP client is included and no request was sent.",
            "",
            "## Proposed bounded NSCC pilot (not approved or executable)",
            "",
            "Gold-free representative candidates are selected by visible operator shape only: Q03 (shared-variable multi-anchor conjunction), Q01 (numeric comparison), and Q09 (date comparison). Their exact frozen question IDs and topic IDs are recorded in `reports/CWQ50_GROUNDING_PILOT_READINESS.md`. They do not yet have real relation-discovery artifacts or plans.",
            "",
            "Proposed ceiling after prerequisites are met: **24 discovery attempts** (at most 12 logical queries, one retry each) + **60 per-atom control attempts** (20 per question) + **60 conjunction-treatment attempts** (20 per question) = **144 total physical SPARQL attempts**, counting all retries; **30 seconds per request**; **30 minutes total wall time**; concurrency one; and **0 model requests / 0 model tokens** only if a pinned local selector/builder is used. Stop before dispatch on an endpoint/hash/budget mismatch. During the pilot, stop on any per-stage or total attempt cap, wall-time/spend cap, redirect/host change, malformed or incomplete response, missing trace/ledger evidence, or answer/provenance mismatch. A retry is permitted once per logical query; retries consume the same stage and total caps.",
            "",
            "Known: the three gold-free candidates are Q03 (two-anchor shared-variable join), Q01 (numeric comparison), and Q09 (date comparison), and both execution arms must use the same plan hash. Their exact IDs and topic IDs are in `reports/CWQ50_GROUNDING_PILOT_READINESS.md`. Unknown: valid plans and relation provenance, NSCC host, exact HTTPS SPARQL endpoint/snapshot, endpoint quota/cost, maximum spend, response-size cap, live client, and authorization reference. The allowlist must contain only the exact approved endpoint; hidden retries and redirects must be disabled and verified. Because endpoint cost is unknown, the maximum total spend is `UNKNOWN`; this proposal cannot be approved or dispatched. No production live client or pilot CLI exists. CoR and TGAR remain separate reference baselines and are not part of this execution-only pilot.",
            "",
            "## Professor-facing summary",
            "",
            "Demonstrated: typed directed relation atoms, shared-variable natural joins, typed numeric/date comparison filters, provenance-preserving filtering, conjunction pushdown, a mock-only paired runner, and a hash-checked relation-discovery/replay interface. Tests use synthetic relation evidence only. These are architectural results, not CWQ accuracy gains.",
            "",
            f"Not demonstrated: any correctly grounded plan for these 50 questions, a CWQ score, improvement over CoR/TGAR, endpoint-side work/latency/cost, or generalization. The audited operation profile is {counts['supported']} structurally representable, {counts['uncertain']} uncertain, and {counts['unsupported']} currently unsupported; all 50 remain without verified real predicates/plans. CoR/TGAR source was reviewed from the pinned archive, but no verified relation catalog or approved gold-free per-question discovery/selection output was found. The next gate is to capture real, complete, snapshot-pinned relation candidates and directional selections, then build the gold-free plans. Superlatives and interval operations still need distinct operators.",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", default="data/cwq50_gold_free_plan_inputs.jsonl")
    parser.add_argument("--output", help="write a new report file; existing files are never overwritten")
    args = parser.parse_args(argv)
    report = render_markdown(load_question_coverage(args.inputs))
    if args.output:
        output = Path(args.output)
        try:
            with output.open("x", encoding="utf-8") as handle:
                handle.write(report)
        except FileExistsError:
            parser.error(f"refusing to overwrite existing output: {output}")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
