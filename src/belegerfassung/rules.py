from __future__ import annotations

from collections.abc import Collection
from decimal import Decimal

from belegerfassung.domain import (
    UNKNOWN_VENDOR,
    Classification,
    DocumentType,
    Extraction,
    GateResult,
    Route,
    StackPart,
)
from belegerfassung.parsing import covers_every_page_once

CONFIDENCE_THRESHOLD = 0.85
ALLOWED_TAX_RATES: frozenset[Decimal] = frozenset({Decimal("0.19"), Decimal("0.07")})
SUM_TOLERANCE = Decimal("0.01")
TAX_TOLERANCE = Decimal("0.02")


def normalize_tax_rate(rate: Decimal) -> Decimal:
    fraction = rate / 100 if rate > 1 else rate
    return fraction.quantize(Decimal("0.01"))


def arithmetic_problems(extraction: Extraction) -> list[str]:
    net, rate, tax, gross = extraction.net, extraction.tax_rate, extraction.tax, extraction.gross
    if net is None or rate is None or tax is None or gross is None:
        return ["totals incomplete: net, tax rate, tax and gross are required"]
    problems: list[str] = []
    fraction = normalize_tax_rate(rate)
    if fraction not in ALLOWED_TAX_RATES:
        problems.append(f"tax rate {fraction * 100:.0f} % is not a German VAT rate")
    if abs(net + tax - gross) > SUM_TOLERANCE:
        problems.append(f"net {net} + tax {tax} != gross {gross}")
    if abs(net * fraction - tax) > TAX_TOLERANCE:
        problems.append(f"tax {tax} does not match {fraction * 100:.0f} % of net {net}")
    return problems


def duplicate_key(vendor_key: str, invoice_number: str | None) -> str | None:
    if not invoice_number:
        return None
    return f"{vendor_key}|{''.join(invoice_number.split()).upper()}"


def gate(
    classification: Classification,
    extraction: Extraction,
    booked_keys: Collection[str],
    threshold: float = CONFIDENCE_THRESHOLD,
) -> GateResult:
    if classification.document_type != DocumentType.INVOICE:
        return GateResult(
            Route.NEEDS_REVIEW, (f"document type is {classification.document_type}, not invoice",)
        )
    reasons: list[str] = []
    if classification.document_type_confidence < threshold:
        reasons.append(f"document type confidence {classification.document_type_confidence:.2f}")
    if classification.vendor_key == UNKNOWN_VENDOR:
        reasons.append("vendor is not in master data")
    elif classification.vendor_confidence < threshold:
        reasons.append(f"vendor confidence {classification.vendor_confidence:.2f}")
    if classification.formally_complete_probability < threshold:
        reasons.append(
            "mandatory invoice fields incomplete "
            f"(probability {classification.formally_complete_probability:.2f})"
        )
    if not extraction.invoice_number:
        reasons.append("invoice number missing")
    reasons.extend(arithmetic_problems(extraction))
    key = duplicate_key(classification.vendor_key, extraction.invoice_number)
    if key is not None and key in booked_keys:
        reasons.append("invoice already booked")
    if reasons:
        return GateResult(Route.NEEDS_REVIEW, tuple(reasons))
    return GateResult(Route.APPROVED)


SOFT_REASON_PREFIXES = (
    "document type confidence",
    "vendor confidence",
    "mandatory invoice fields incomplete",
)


def needs_second_opinion(result: GateResult) -> bool:
    return bool(result.reasons) and all(
        reason.startswith(SOFT_REASON_PREFIXES) for reason in result.reasons
    )


NEVER_FILED_TYPES = frozenset({DocumentType.FRAUDULENT_INVOICE.value, "unrecognized"})
PAGE_SPLIT_UNCLEAR = "page split unclear"


def file_route(
    classification: Classification,
    extraction: Extraction,
    booked_keys: Collection[str],
    threshold: float = CONFIDENCE_THRESHOLD,
) -> GateResult:
    if classification.document_type == DocumentType.INVOICE:
        return gate(classification, extraction, booked_keys, threshold)
    if classification.document_type in NEVER_FILED_TYPES:
        return GateResult(Route.NEEDS_REVIEW, (f"document type is {classification.document_type}",))
    reasons: list[str] = []
    if classification.document_type_confidence < threshold:
        reasons.append(f"document type confidence {classification.document_type_confidence:.2f}")
    if classification.vendor_key == UNKNOWN_VENDOR:
        reasons.append("vendor is not in master data")
    elif classification.vendor_confidence < threshold:
        reasons.append(f"vendor confidence {classification.vendor_confidence:.2f}")
    if reasons:
        return GateResult(Route.NEEDS_REVIEW, tuple(reasons))
    return GateResult(Route.FILED)


def decide_stack(
    parts: tuple[StackPart, ...], page_count: int, booked_keys: Collection[str]
) -> tuple[GateResult, ...]:
    if not covers_every_page_once(parts, page_count):
        return tuple(GateResult(Route.NEEDS_REVIEW, (PAGE_SPLIT_UNCLEAR,)) for _ in parts)
    booked = set(booked_keys)
    results: list[GateResult] = []
    for part in parts:
        result = file_route(part.classification, part.extraction, booked)
        key = duplicate_key(part.classification.vendor_key, part.extraction.invoice_number)
        if result.route == Route.APPROVED and key is not None:
            booked.add(key)
        results.append(result)
    return tuple(results)


def stack_needs_second_opinion(parts: tuple[StackPart, ...], page_count: int) -> bool:
    if not covers_every_page_once(parts, page_count):
        return True
    return any(
        needs_second_opinion(file_route(part.classification, part.extraction, ())) for part in parts
    )
