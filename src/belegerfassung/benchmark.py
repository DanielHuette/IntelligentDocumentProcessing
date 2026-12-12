from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from belegerfassung.corpus.files import document_input
from belegerfassung.domain import Classification, Extraction, LabeledDocument
from belegerfassung.errors import BelegerfassungError, ProviderError
from belegerfassung.systems import SYSTEMS_BY_KEY, Answer, Clients, SystemSpec, answer

logger = logging.getLogger(__name__)


def answer_record(doc_id: str, result: Answer) -> dict[str, Any]:
    return {
        "doc_id": doc_id,
        "classification": asdict(result.classification),
        "extraction": {
            key: str(value) if isinstance(value, Decimal) else value
            for key, value in asdict(result.extraction).items()
        },
        "latency_ms": round(result.latency_ms, 1),
        "cost_usd": str(result.cost_usd),
    }


def error_record(doc_id: str, error: Exception) -> dict[str, Any]:
    return {"doc_id": doc_id, "error": f"{type(error).__name__}: {error}"[:500]}


def answer_from_record(record: dict[str, Any]) -> Answer | None:
    if "error" in record:
        return None
    raw = record["extraction"]

    def amount(key: str) -> Decimal | None:
        return None if raw.get(key) is None else Decimal(raw[key])

    extraction = Extraction(
        vendor_name=raw.get("vendor_name"),
        invoice_number=raw.get("invoice_number"),
        invoice_date=raw.get("invoice_date"),
        net=amount("net"),
        tax_rate=amount("tax_rate"),
        tax=amount("tax"),
        gross=amount("gross"),
        summary=raw.get("summary", ""),
        notes=tuple(raw.get("notes", ())),
    )
    return Answer(
        Classification(**record["classification"]),
        extraction,
        float(record["latency_ms"]),
        Decimal(record["cost_usd"]),
    )


def load_records(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    records: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                record = json.loads(line)
                records[record["doc_id"]] = record
    return records


def spent_usd(raw_dir: Path, provider: str) -> Decimal:
    total = Decimal(0)
    for path in raw_dir.glob("*.jsonl"):
        spec = SYSTEMS_BY_KEY.get(path.stem)
        if spec is None or spec.provider != provider:
            continue
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line) if line.strip() else {}
                total += Decimal(record.get("cost_usd", "0"))
    return total


def run_system(
    spec: SystemSpec,
    documents: Sequence[LabeledDocument],
    files_dir: Path,
    clients: Clients,
    raw_dir: Path,
    *,
    concurrency: int,
    money_left: Callable[[], Decimal],
) -> int:
    path = raw_dir / f"{spec.key}.jsonl"
    raw_dir.mkdir(parents=True, exist_ok=True)
    stored = load_records(path)
    pending = [d for d in documents if d.doc_id not in stored or "error" in stored[d.doc_id]]

    def run(document: LabeledDocument) -> dict[str, Any]:
        try:
            return answer_record(
                document.doc_id, answer(spec, clients, document_input(document, files_dir))
            )
        except ProviderError as error:
            logger.warning("%s %s failed: %s", spec.key, document.doc_id, error)
            return error_record(document.doc_id, error)

    answered = 0
    with path.open("a", encoding="utf-8") as stream, ThreadPoolExecutor(concurrency) as pool:
        for start in range(0, len(pending), concurrency):
            left = money_left()
            if left <= 0:
                raise BelegerfassungError(
                    f"{spec.provider} budget used up ({left:.4f} USD left); "
                    f"{spec.key} stopped after {answered} documents"
                )
            for record in pool.map(run, pending[start : start + concurrency]):
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                answered += "error" not in record
    logger.info("%s: %d documents answered", spec.key, answered)
    return answered
