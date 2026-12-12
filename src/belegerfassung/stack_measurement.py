from __future__ import annotations

import json
import logging
import statistics
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from belegerfassung.corpus.files import DocumentInput
from belegerfassung.domain import LabeledStack, Route, StackPart, StackTruthPart
from belegerfassung.errors import BelegerfassungError, ProviderError
from belegerfassung.providers.base import CallResult, Usage
from belegerfassung.rules import decide_stack
from belegerfassung.systems import (
    ANTHROPIC_PRICES,
    STACK_SYSTEM,
    SYSTEMS_BY_KEY,
    Clients,
    StackAnswer,
    StackDecision,
    SystemSpec,
    call_stack,
    stack_answer,
    staged_stack,
)

logger = logging.getLogger(__name__)

STACK_SYSTEMS = ("haiku", "sonnet")
STAGED = "haiku>sonnet"
LABELS = {
    "haiku": "Claude Haiku 5.5",
    "sonnet": "Claude Sonnet 5.5",
    STAGED: "Claude Haiku 5.5, unsure stacks to Claude Sonnet 5.5",
}
AUTOMATIC = frozenset({Route.APPROVED, Route.FILED})
PAGES_PER_COST_UNIT = 100

type RawAnswers = dict[str, dict[str, dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class StackMetrics:
    key: str
    label: str
    stacks: int
    pages: int
    documents: int
    split_correct: int
    type_correct: int
    customer_correct: int
    outcome_correct: int
    wrongly_automatic: int
    needless_reviews: int
    escalated_stacks: int
    cost_usd: str
    cost_per_100_pages_usd: str
    median_seconds_per_stack: float


def raw_path(raw_dir: Path, key: str) -> Path:
    return raw_dir / f"{key}.jsonl"


def _load_raw(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    records = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    return {record["stack_id"]: record for record in records}


def _record_cost(key: str, record: dict[str, Any]) -> Decimal:
    usage = Usage(record["input_tokens"], record["output_tokens"])
    return ANTHROPIC_PRICES[SYSTEMS_BY_KEY[key].model].cost(usage)


def spent_usd(raw_dir: Path) -> Decimal:
    return sum(
        (
            _record_cost(key, record)
            for key in STACK_SYSTEMS
            for record in _load_raw(raw_path(raw_dir, key)).values()
        ),
        Decimal(0),
    )


def run_stacks(
    spec: SystemSpec,
    stacks: list[LabeledStack],
    files_dir: Path,
    clients: Clients,
    raw_dir: Path,
    *,
    budget_usd: Decimal,
) -> int:
    path = raw_path(raw_dir, spec.key)
    path.parent.mkdir(parents=True, exist_ok=True)
    done = _load_raw(path)
    answered = 0
    for stack in stacks:
        if stack.stack_id in done:
            continue
        if spent_usd(raw_dir) >= budget_usd:
            raise BelegerfassungError(f"budget of {budget_usd} USD reached before {stack.stack_id}")
        pdf = (files_dir / f"{stack.stack_id}.pdf").read_bytes()
        try:
            result = call_stack(spec, clients, DocumentInput(pdf=pdf, page_count=len(stack.pages)))
            record: dict[str, Any] = {
                "stack_id": stack.stack_id,
                "payload": result.payload,
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "latency_ms": result.latency_ms,
            }
        except ProviderError as error:
            logger.warning("%s failed on %s: %s", spec.key, stack.stack_id, error)
            record = {
                "stack_id": stack.stack_id,
                "payload": {},
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": 0.0,
                "error": str(error),
            }
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        answered += 1
    return answered


def _answer(key: str, record: dict[str, Any]) -> StackAnswer:
    result = CallResult(
        record["payload"],
        Usage(record["input_tokens"], record["output_tokens"]),
        record["latency_ms"],
    )
    return stack_answer(SYSTEMS_BY_KEY[key], result)


def _decision(
    key: str, stack: LabeledStack, raw: dict[str, dict[str, dict[str, Any]]]
) -> StackDecision:
    page_count = len(stack.pages)
    if key == STAGED:
        return staged_stack(
            _answer("haiku", raw["haiku"][stack.stack_id]),
            lambda: _answer("sonnet", raw["sonnet"][stack.stack_id]),
            page_count,
            (),
        )
    answer = _answer(key, raw[key][stack.stack_id])
    results = decide_stack(answer.parts, page_count, ())
    return StackDecision(answer, results, False, answer.latency_ms, answer.cost_usd)


def _automatic_is_right(part: StackPart, route: Route, truth: StackTruthPart | None) -> bool:
    return (
        truth is not None
        and truth.truth.route == route
        and part.classification.document_type == truth.truth.document_type.value
        and part.classification.vendor_key == truth.truth.vendor_key
    )


def score_stacks(key: str, stacks: list[LabeledStack], raw: RawAnswers) -> StackMetrics:
    counts = dict.fromkeys(
        ("documents", "split", "type", "customer", "outcome", "wrong", "needless", "escalated"), 0
    )
    cost = Decimal(0)
    seconds: list[float] = []
    for stack in stacks:
        decision = _decision(key, stack, raw)
        cost += decision.cost_usd
        seconds.append(decision.latency_ms / 1000)
        counts["escalated"] += decision.escalated
        predicted = {
            (part.first_page, part.last_page): (part, result.route)
            for part, result in zip(decision.answer.parts, decision.results, strict=True)
        }
        truths = {(part.first_page, part.last_page): part for part in stack.parts}
        for span, truth in truths.items():
            counts["documents"] += 1
            if span not in predicted:
                continue
            part, route = predicted[span]
            counts["split"] += 1
            counts["type"] += part.classification.document_type == truth.truth.document_type.value
            counts["customer"] += part.classification.vendor_key == truth.truth.vendor_key
            if route in AUTOMATIC:
                counts["outcome"] += _automatic_is_right(part, route, truth)
            else:
                counts["outcome"] += truth.truth.route == Route.NEEDS_REVIEW
                counts["needless"] += truth.truth.route in AUTOMATIC
        for span, (part, route) in predicted.items():
            if route in AUTOMATIC and not _automatic_is_right(part, route, truths.get(span)):
                counts["wrong"] += 1
    pages = sum(len(stack.pages) for stack in stacks)
    return StackMetrics(
        key=key,
        label=LABELS[key],
        stacks=len(stacks),
        pages=pages,
        documents=counts["documents"],
        split_correct=counts["split"],
        type_correct=counts["type"],
        customer_correct=counts["customer"],
        outcome_correct=counts["outcome"],
        wrongly_automatic=counts["wrong"],
        needless_reviews=counts["needless"],
        escalated_stacks=counts["escalated"],
        cost_usd=str(cost.quantize(Decimal("0.0001"))),
        cost_per_100_pages_usd=str(
            (cost * PAGES_PER_COST_UNIT / pages).quantize(Decimal("0.0001"))
        ),
        median_seconds_per_stack=round(statistics.median(seconds), 1),
    )


def evaluate_stacks(stacks: list[LabeledStack], raw_dir: Path) -> list[StackMetrics]:
    raw = {key: _load_raw(raw_path(raw_dir, key)) for key in STACK_SYSTEMS}
    complete = [key for key in STACK_SYSTEMS if all(s.stack_id in raw[key] for s in stacks)]
    keys = [*complete, STAGED] if len(complete) == len(STACK_SYSTEMS) else complete
    return [score_stacks(key, stacks, raw) for key in keys]


def write_stack_summary(metrics: list[StackMetrics], spent: Decimal, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "production": STACK_SYSTEM,
        "systems": [asdict(entry) for entry in metrics],
        "spent_usd": str(spent),
    }
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
