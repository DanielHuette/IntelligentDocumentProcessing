from __future__ import annotations

import io
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from belegerfassung.config import Settings
from belegerfassung.corpus.stacks import sample_stack, stack_pdf
from belegerfassung.domain import (
    Channel,
    Classification,
    DocumentType,
    Extraction,
    GroundTruth,
    LabeledStack,
    Route,
    StackPart,
    StackTruthPart,
)
from belegerfassung.errors import BelegerfassungError, ResponseFormatError
from belegerfassung.parsing import covers_every_page_once, stack_parts_from_payload
from belegerfassung.rules import (
    PAGE_SPLIT_UNCLEAR,
    decide_stack,
    file_route,
    stack_needs_second_opinion,
)
from belegerfassung.stack_measurement import (
    STAGED,
    raw_path,
    run_stacks,
    score_stacks,
)
from belegerfassung.systems import SYSTEMS_BY_KEY, Clients, StackAnswer, staged_stack

CONFIDENT_NOTE = Classification("delivery_note", 0.99, "aws", 0.98, 0.1)
NO_AMOUNTS = Extraction(None, None, None, None, None, None, None, "")


def invoice_extraction(number: str = "R-1") -> Extraction:
    return Extraction(
        "AWS", number, "2026-10-01", Decimal(100), Decimal(19), Decimal(19), Decimal(119), ""
    )


def part(first: int, last: int, classification: Classification = CONFIDENT_NOTE) -> StackPart:
    return StackPart(first, last, classification, NO_AMOUNTS)


@pytest.mark.parametrize(
    ("spans", "page_count", "covered"),
    [
        ([(1, 2), (3, 3)], 3, True),
        ([(1, 1)], 1, True),
        ([(1, 2), (4, 4)], 4, False),
        ([(1, 2), (2, 3)], 3, False),
        ([(1, 2)], 3, False),
        ([(1, 3)], 2, False),
        ([(2, 3)], 3, False),
        ([(1, 1), (3, 2)], 3, False),
    ],
)
def test_every_page_must_belong_to_exactly_one_document(
    spans: list[tuple[int, int]], page_count: int, covered: bool
) -> None:
    parts = tuple(part(first, last) for first, last in spans)
    assert covers_every_page_once(parts, page_count) is covered


def test_stack_answer_is_read_into_parts() -> None:
    payload = {
        "documents": [
            {"first_page": 1, "last_page": 2, "document_type": "contract", "vendor_key": "aws"},
            {"first_page": 3.0, "last_page": 3, "document_type": "invoice", "net": "10,00"},
        ]
    }
    parts = stack_parts_from_payload(payload)
    assert [(p.first_page, p.last_page) for p in parts] == [(1, 2), (3, 3)]
    assert parts[0].classification.vendor_key == "aws"
    assert parts[1].extraction.net == Decimal("10.00")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"documents": []},
        {"documents": "1-3"},
        {"documents": [["1", "3"]]},
        {"documents": [{"first_page": "1", "last_page": 1, "document_type": "invoice"}]},
        {"documents": [{"first_page": True, "last_page": 1, "document_type": "invoice"}]},
        {"documents": [{"first_page": 1.5, "last_page": 2, "document_type": "invoice"}]},
        {"documents": [{"first_page": 1, "last_page": 1}]},
    ],
)
def test_malformed_stack_answers_are_rejected(payload: dict[str, Any]) -> None:
    with pytest.raises(ResponseFormatError):
        stack_parts_from_payload(payload)


@pytest.mark.parametrize(
    ("classification", "route", "reasons"),
    [
        (CONFIDENT_NOTE, Route.FILED, ()),
        (
            Classification("delivery_note", 0.84, "aws", 0.98, 0.1),
            Route.NEEDS_REVIEW,
            ("document type confidence 0.84",),
        ),
        (Classification("delivery_note", 0.85, "aws", 0.85, 0.1), Route.FILED, ()),
        (
            Classification("contract", 0.99, "aws", 0.84, 0.1),
            Route.NEEDS_REVIEW,
            ("vendor confidence 0.84",),
        ),
        (
            Classification("quote", 0.99, "unknown", 0.99, 0.1),
            Route.NEEDS_REVIEW,
            ("vendor is not in master data",),
        ),
        (
            Classification("fraudulent_invoice", 0.99, "unknown", 0.99, 0.1),
            Route.NEEDS_REVIEW,
            ("document type is fraudulent_invoice",),
        ),
        (
            Classification("unrecognized", 0.99, "aws", 0.99, 0.1),
            Route.NEEDS_REVIEW,
            ("document type is unrecognized",),
        ),
    ],
)
def test_documents_other_than_invoices_are_filed_only_when_sure(
    classification: Classification, route: Route, reasons: tuple[str, ...]
) -> None:
    result = file_route(classification, NO_AMOUNTS, ())
    assert result.route == route
    assert result.reasons == reasons


def test_invoices_in_a_stack_go_through_the_invoice_gate() -> None:
    invoice = Classification("invoice", 0.99, "aws", 0.99, 0.95)
    assert file_route(invoice, invoice_extraction(), ()).route == Route.APPROVED


def test_a_second_copy_of_an_invoice_in_the_same_stack_is_not_booked() -> None:
    invoice = Classification("invoice", 0.99, "aws", 0.99, 0.95)
    parts = (
        StackPart(1, 1, invoice, invoice_extraction("R 77")),
        StackPart(2, 2, invoice, invoice_extraction("r77")),
    )
    results = decide_stack(parts, 2, ())
    assert results[0].route == Route.APPROVED
    assert results[1].route == Route.NEEDS_REVIEW
    assert results[1].reasons == ("invoice already booked",)


def test_an_unclear_page_split_sends_every_document_to_review() -> None:
    results = decide_stack((part(1, 1), part(3, 3)), 3, ())
    assert all(result.reasons == (PAGE_SPLIT_UNCLEAR,) for result in results)


@pytest.mark.parametrize(
    ("parts", "page_count", "expected"),
    [
        ((part(1, 2), part(3, 3)), 3, False),
        ((part(1, 2),), 3, True),
        ((part(1, 1, Classification("contract", 0.6, "aws", 0.99, 0.1)),), 1, True),
        ((part(1, 1, Classification("quote", 0.99, "unknown", 0.2, 0.1)),), 1, False),
    ],
)
def test_sonnet_rereads_a_stack_only_when_the_doubt_is_soft(
    parts: tuple[StackPart, ...], page_count: int, expected: bool
) -> None:
    assert stack_needs_second_opinion(parts, page_count) is expected


def test_the_staged_stack_takes_sonnets_answer_when_haiku_is_unsure() -> None:
    unsure = StackAnswer((part(1, 1),), 1000, Decimal("0.001"))
    sure = StackAnswer((part(1, 2),), 4000, Decimal("0.05"))
    decision = staged_stack(unsure, lambda: sure, 2, ())
    assert decision.escalated
    assert decision.answer is sure
    assert decision.results[0].route == Route.FILED
    assert decision.cost_usd == Decimal("0.051")


def test_the_sample_stack_matches_the_project_page() -> None:
    stack = sample_stack()
    routes = Counter(part.truth.route for part in stack.parts)
    assert len(stack.pages) == 100
    assert len(stack.parts) == 64
    assert routes[Route.NEEDS_REVIEW] == 3
    assert covers_every_page_once(tuple(part(p.first_page, p.last_page) for p in stack.parts), 100)


def test_a_stack_pdf_has_one_page_per_stack_page() -> None:
    stack = LabeledStack("t", Channel.PDF, ("Seite eins", "Seite zwei", "drei"), ())
    assert len(PdfReader(io.BytesIO(stack_pdf(stack))).pages) == 3


def labeled(route: Route, document_type: DocumentType = DocumentType.DELIVERY_NOTE) -> LabeledStack:
    truth = GroundTruth(document_type, "aws", False, None, None, route)
    return LabeledStack("s1", Channel.PDF, ("a", "b"), (StackTruthPart(1, 2, truth),))


def raw_answer(document_type: str, vendor: str, first: int = 1) -> dict[str, Any]:
    entry = {
        "first_page": first,
        "last_page": 2,
        "document_type": document_type,
        "document_type_confidence": 0.99,
        "vendor_key": vendor,
        "vendor_confidence": 0.99,
    }
    return {
        "s1": {
            "stack_id": "s1",
            "payload": {"documents": [entry]},
            "input_tokens": 1000,
            "output_tokens": 100,
            "latency_ms": 2000.0,
        }
    }


@pytest.mark.parametrize(
    ("answer", "outcome", "wrong", "split"),
    [
        (raw_answer("delivery_note", "aws"), 1, 0, 1),
        (raw_answer("delivery_note", "telekom"), 0, 1, 1),
        (raw_answer("contract", "aws"), 0, 1, 1),
        (raw_answer("delivery_note", "unknown"), 0, 0, 1),
    ],
)
def test_stack_scoring_counts_filing_with_the_wrong_customer_as_wrong(
    answer: dict[str, Any], outcome: int, wrong: int, split: int
) -> None:
    metrics = score_stacks("haiku", [labeled(Route.FILED)], {"haiku": answer})
    assert metrics.outcome_correct == outcome
    assert metrics.wrongly_automatic == wrong
    assert metrics.split_correct == split
    assert metrics.needless_reviews == 1 - outcome - wrong


def test_stack_scoring_counts_a_filed_document_with_wrong_pages_as_wrong() -> None:
    raw = {"haiku": raw_answer("delivery_note", "aws"), "sonnet": raw_answer("x", "aws")}
    raw["haiku"]["s1"]["payload"]["documents"] = [
        {**raw["haiku"]["s1"]["payload"]["documents"][0], "last_page": 1},
        {**raw["haiku"]["s1"]["payload"]["documents"][0], "first_page": 2},
    ]
    metrics = score_stacks("haiku", [labeled(Route.FILED)], raw)
    assert metrics.split_correct == 0
    assert metrics.wrongly_automatic == 2
    staged = score_stacks(STAGED, [labeled(Route.FILED)], raw)
    assert staged.escalated_stacks == 0


def test_measurement_stops_at_the_budget(tmp_path: Path, settings: Settings) -> None:
    raw_dir = tmp_path / "raw"
    raw_path(raw_dir, "haiku").parent.mkdir(parents=True)
    spent = {"stack_id": "old", "payload": {}, "input_tokens": 10_000_000, "output_tokens": 0}
    raw_path(raw_dir, "haiku").write_text(json.dumps(spent) + "\n", encoding="utf-8")
    clients = Clients(settings)
    try:
        with pytest.raises(BelegerfassungError, match="budget"):
            run_stacks(
                SYSTEMS_BY_KEY["haiku"],
                [labeled(Route.FILED)],
                tmp_path,
                clients,
                raw_dir,
                budget_usd=Decimal("1.00"),
            )
    finally:
        clients.close()
