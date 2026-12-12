from __future__ import annotations

from decimal import Decimal

import pytest

from belegerfassung.config import Settings
from belegerfassung.corpus import generate_corpus
from belegerfassung.domain import Classification, Extraction, LabeledDocument


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        anthropic_api_key="test-anthropic",
        openrouter_api_key="test-openrouter",
        belegerfassung_db_passwort="test-db",
        max_attempts=2,
    )


@pytest.fixture
def confident_invoice() -> Classification:
    return Classification("invoice", 0.99, "telekom", 0.98, 0.95)


@pytest.fixture
def clean_extraction() -> Extraction:
    return Extraction(
        vendor_name="Telekom Deutschland GmbH",
        invoice_number="412 7781 30519",
        invoice_date="2026-10-02",
        net=Decimal("152.15"),
        tax_rate=Decimal("19"),
        tax=Decimal("28.91"),
        gross=Decimal("181.06"),
        summary="Mobilfunkrechnung.",
    )


@pytest.fixture(scope="session")
def corpus() -> list[LabeledDocument]:
    return generate_corpus(250, 2027)
