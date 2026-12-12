from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from belegerfassung.domain import (
    UNKNOWN_VENDOR,
    Classification,
    DocumentType,
    Extraction,
    StackPart,
)
from belegerfassung.errors import ResponseFormatError
from belegerfassung.vendors import VENDORS_BY_KEY

_NUMBER = re.compile(r"-?[\d.,]+")
THOUSANDS_GROUP_DIGITS = 3
VALID_TYPES = frozenset(t.value for t in DocumentType)


def parse_amount(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    match = _NUMBER.search(str(value))
    if match is None:
        return None
    try:
        return Decimal(_plain_number(match.group())).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _plain_number(text: str) -> str:
    if "," in text and "." in text:
        decimal_mark: str | None = "," if text.rfind(",") > text.rfind(".") else "."
    elif "," in text or "." in text:
        mark = "," if "," in text else "."
        last_group = text.rsplit(mark, 1)[1]
        is_grouping = text.count(mark) > 1 or len(last_group) == THOUSANDS_GROUP_DIGITS
        decimal_mark = None if is_grouping else mark
    else:
        decimal_mark = None
    grouping_marks = {",", "."} - {decimal_mark}
    digits = "".join(char for char in text if char not in grouping_marks)
    return digits.replace(decimal_mark, ".") if decimal_mark else digits


def _probability(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(max(number, 0.0), 1.0)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def extraction_from_payload(payload: dict[str, Any]) -> Extraction:
    notes = payload.get("notes") or []
    return Extraction(
        vendor_name=_text(payload.get("vendor_name")),
        invoice_number=_text(payload.get("invoice_number")),
        invoice_date=_text(payload.get("invoice_date")),
        net=parse_amount(payload.get("net")),
        tax_rate=parse_amount(payload.get("tax_rate")),
        tax=parse_amount(payload.get("tax")),
        gross=parse_amount(payload.get("gross")),
        summary=_text(payload.get("summary")) or "",
        notes=tuple(str(note) for note in notes) if isinstance(notes, list) else (str(notes),),
    )


def classification_from_payload(payload: dict[str, Any]) -> Classification:
    document_type = str(payload.get("document_type", "")).strip()
    if not document_type:
        raise ResponseFormatError("answer has no document_type")
    vendor_key = str(payload.get("vendor_key", UNKNOWN_VENDOR)).strip()
    if vendor_key not in VENDORS_BY_KEY:
        vendor_key = UNKNOWN_VENDOR
    return Classification(
        document_type=document_type if document_type in VALID_TYPES else "unrecognized",
        document_type_confidence=_probability(payload.get("document_type_confidence")),
        vendor_key=vendor_key,
        vendor_confidence=_probability(payload.get("vendor_confidence")),
        formally_complete_probability=_probability(payload.get("formally_complete_probability")),
    )


def _page_number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value):
        raise ResponseFormatError(f"page number {value!r} is not a whole number")
    return int(value)


def stack_parts_from_payload(payload: dict[str, Any]) -> tuple[StackPart, ...]:
    entries = payload.get("documents")
    if not isinstance(entries, list) or not entries:
        raise ResponseFormatError("answer has no documents list")
    parts: list[StackPart] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ResponseFormatError("every document entry must be an object")
        parts.append(
            StackPart(
                first_page=_page_number(entry.get("first_page")),
                last_page=_page_number(entry.get("last_page")),
                classification=classification_from_payload(entry),
                extraction=extraction_from_payload(entry),
            )
        )
    return tuple(parts)


def covers_every_page_once(parts: tuple[StackPart, ...], page_count: int) -> bool:
    expected_first = 1
    for part in parts:
        if part.first_page != expected_first or part.last_page < part.first_page:
            return False
        expected_first = part.last_page + 1
    return expected_first == page_count + 1
