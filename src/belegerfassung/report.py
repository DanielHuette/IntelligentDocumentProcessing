from __future__ import annotations

import itertools
import json
import statistics
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from belegerfassung.benchmark import answer_from_record, load_records
from belegerfassung.domain import Channel, DocumentType, GateResult, LabeledDocument, Route
from belegerfassung.rules import duplicate_key, gate
from belegerfassung.systems import PRICES_CHECKED, SYSTEMS, Answer, Decision, SystemSpec, staged

AMOUNT_TYPES = frozenset({DocumentType.INVOICE, DocumentType.CREDIT_NOTE})
PRODUCTION_KEY = "haiku>sonnet"
TOP_COMBINATIONS = 10


Policy = Callable[[str, Collection[str]], Decision | None]
Answers = dict[str, Answer | None]


@dataclass(frozen=True, slots=True)
class Metrics:
    key: str
    label: str
    documents: int
    failures: int
    route_correct: int
    document_type_accuracy: float
    vendor_accuracy: float
    gross_accuracy: float
    route_accuracy: float
    wrongly_approved: int
    needless_reviews: int
    latency_p50_ms: float
    latency_p95_ms: float
    cost_per_1000_usd: float


def _share(hits: int, total: int) -> float:
    return round(100 * hits / total, 1) if total else 0.0


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return round(ordered[index], 0)


def load_answers(raw_dir: Path, key: str) -> Answers:
    return {
        doc_id: answer_from_record(record)
        for doc_id, record in load_records(raw_dir / f"{key}.jsonl").items()
    }


def single(answers: Answers) -> Policy:
    def decide(doc_id: str, booked: Collection[str]) -> Decision | None:
        found = answers.get(doc_id)
        if found is None:
            return None
        verdict = gate(found.classification, found.extraction, booked)
        return Decision(verdict, found, found.latency_ms, found.cost_usd)

    return decide


def escalating(first: Answers, second: Answers) -> Policy:
    def decide(doc_id: str, booked: Collection[str]) -> Decision | None:
        primary, fallback = first.get(doc_id), second.get(doc_id)
        if primary is None or fallback is None:
            return None
        return staged(primary, lambda: fallback, booked)

    return decide


def unanimous(first: Answers, second: Answers) -> Policy:
    def decide(doc_id: str, booked: Collection[str]) -> Decision | None:
        primary, other = first.get(doc_id), second.get(doc_id)
        if primary is None or other is None:
            return None
        verdicts = [gate(a.classification, a.extraction, booked) for a in (primary, other)]
        approved = all(v.route == Route.APPROVED for v in verdicts)
        reasons = tuple(reason for v in verdicts for reason in v.reasons)
        verdict = (
            GateResult(Route.APPROVED) if approved else GateResult(Route.NEEDS_REVIEW, reasons)
        )
        return Decision(
            verdict,
            primary,
            max(primary.latency_ms, other.latency_ms),
            primary.cost_usd + other.cost_usd,
        )

    return decide


def score(key: str, label: str, policy: Policy, corpus: Sequence[LabeledDocument]) -> Metrics:
    booked: set[str] = set()
    hits = {"type": 0, "vendor": 0, "gross": 0, "route": 0}
    amount_docs = failures = wrongly_approved = needless = 0
    latencies: list[float] = []
    cost = Decimal(0)
    for document in corpus:
        truth = document.truth
        expects_amount = truth.document_type in AMOUNT_TYPES and truth.amounts is not None
        amount_docs += expects_amount
        decision = policy(document.doc_id, booked)
        if decision is None:
            failures += 1
            hits["route"] += truth.route == Route.NEEDS_REVIEW
            continue
        used = decision.answer
        latencies.append(decision.latency_ms)
        cost += decision.cost_usd
        hits["type"] += used.classification.document_type == truth.document_type
        hits["vendor"] += used.classification.vendor_key == truth.vendor_key
        if expects_amount and truth.amounts is not None:
            gross = used.extraction.gross
            hits["gross"] += gross is not None and abs(gross) == truth.amounts.gross
        route = decision.gate.route
        if route == Route.APPROVED:
            booked_key = duplicate_key(
                used.classification.vendor_key, used.extraction.invoice_number
            )
            if booked_key:
                booked.add(booked_key)
        hits["route"] += route == truth.route
        wrongly_approved += route == Route.APPROVED != truth.route
        needless += route == Route.NEEDS_REVIEW != truth.route
    answered = len(corpus) - failures
    return Metrics(
        key=key,
        label=label,
        documents=len(corpus),
        failures=failures,
        route_correct=hits["route"],
        document_type_accuracy=_share(hits["type"], len(corpus)),
        vendor_accuracy=_share(hits["vendor"], len(corpus)),
        gross_accuracy=_share(hits["gross"], amount_docs),
        route_accuracy=_share(hits["route"], len(corpus)),
        wrongly_approved=wrongly_approved,
        needless_reviews=needless,
        latency_p50_ms=round(statistics.median(latencies), 0) if latencies else 0.0,
        latency_p95_ms=_percentile(latencies, 0.95) if latencies else 0.0,
        cost_per_1000_usd=round(float(cost) / answered * 1000, 3) if answered else 0.0,
    )


def ranking(metrics: Metrics) -> tuple[int, float, int, float]:
    return (
        metrics.wrongly_approved,
        -metrics.route_accuracy,
        metrics.failures,
        metrics.cost_per_1000_usd,
    )


def evaluate(
    specs: Sequence[SystemSpec], corpus: Sequence[LabeledDocument], raw_dir: Path
) -> tuple[list[Metrics], list[Metrics]]:
    answers = {
        spec.key: load_answers(raw_dir, spec.key)
        for spec in specs
        if (raw_dir / f"{spec.key}.jsonl").exists()
    }
    labels = {spec.key: spec.label for spec in specs}
    singles = [score(k, labels[k], single(a), corpus) for k, a in answers.items()]
    combinations: list[Metrics] = []
    for first, second in itertools.permutations(answers, 2):
        combinations.append(
            score(
                f"{first}>{second}",
                f"{labels[first]}, unsure cases to {labels[second]}",
                escalating(answers[first], answers[second]),
                corpus,
            )
        )
        if first < second:
            combinations.append(
                score(
                    f"{first}+{second}",
                    f"{labels[first]} and {labels[second]} must both approve",
                    unanimous(answers[first], answers[second]),
                    corpus,
                )
            )
    return sorted(singles, key=ranking), sorted(combinations, key=ranking)


HEADERS = {
    "en": (
        "System",
        "Routing correct",
        "Wrongly approved",
        "Needless reviews",
        "Doc type",
        "Vendor",
        "Gross amount",
        "Median latency",
        "Cost per 1,000 docs",
        "Failures",
    ),
    "de": (
        "System",
        "Richtig entschieden",
        "Fälschlich freigegeben",
        "Unnötig zur Prüfung",
        "Dokumentart",
        "Lieferant",
        "Bruttobetrag",
        "Antwortzeit Median",
        "Kosten je 1.000 Dokumente",
        "Ausfälle",
    ),
}


def markdown_table(rows: Sequence[Metrics], language: str) -> str:
    german = language == "de"

    def num(value: float, digits: int) -> str:
        text = f"{value:,.{digits}f}"
        return text.replace(",", "X").replace(".", ",").replace("X", ".") if german else text

    def money(value: float) -> str:
        return f"{num(value, 2)} $" if german else f"${num(value, 2)}"

    headers = HEADERS[language]
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for m in rows:
        lines.append(
            f"| {m.label} | {num(m.route_accuracy, 1)} % | {m.wrongly_approved} "
            f"| {m.needless_reviews} | {num(m.document_type_accuracy, 1)} % "
            f"| {num(m.vendor_accuracy, 1)} % | {num(m.gross_accuracy, 1)} % "
            f"| {num(m.latency_p50_ms, 0)} ms | {money(m.cost_per_1000_usd)} | {m.failures} |"
        )
    return "\n".join(lines) + "\n"


def corpus_profile(corpus: Sequence[LabeledDocument]) -> dict[str, Any]:
    return {
        "documents": len(corpus),
        "invoices_to_approve": sum(d.truth.route == Route.APPROVED for d in corpus),
        "channels": {c.value: sum(d.channel == c for d in corpus) for c in Channel},
    }


def write_report(
    singles: Sequence[Metrics],
    combinations: Sequence[Metrics],
    corpus: Sequence[LabeledDocument],
    spending: dict[str, str],
    out_dir: Path,
) -> None:
    production = next((m for m in combinations if m.key == PRODUCTION_KEY), None)
    shown = list(combinations[:TOP_COMBINATIONS])
    if production is not None and production not in shown:
        shown.append(production)
    summary: dict[str, Any] = {
        "prices_checked": PRICES_CHECKED,
        "corpus": corpus_profile(corpus),
        "spending_usd": spending,
        "production": None if production is None else asdict(production),
        "systems": [asdict(m) for m in singles],
        "combinations": [asdict(m) for m in combinations],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for language, name in (("en", "benchmark.md"), ("de", "benchmark.de.md")):
        title = (
            ("## Single models", "## Best combinations")
            if language == "en"
            else (
                "## Einzelne Modelle",
                "## Beste Kombinationen",
            )
        )
        text = (
            f"{title[0]}\n\n{markdown_table(singles, language)}\n"
            f"{title[1]}\n\n{markdown_table(shown, language)}"
        )
        (out_dir / name).write_text(text, encoding="utf-8")


def systems_with_answers(raw_dir: Path) -> list[SystemSpec]:
    return [spec for spec in SYSTEMS if (raw_dir / f"{spec.key}.jsonl").exists()]
