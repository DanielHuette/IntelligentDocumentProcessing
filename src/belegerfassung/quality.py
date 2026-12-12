from __future__ import annotations

import json
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path

from belegerfassung.corpus.files import document_input, write_files
from belegerfassung.domain import LabeledDocument
from belegerfassung.errors import BelegerfassungError
from belegerfassung.report import Metrics, score
from belegerfassung.rules import gate, needs_second_opinion
from belegerfassung.systems import SYSTEMS_BY_KEY, Answer, Clients, Decision, answer, staged

ALLOWED_DROP = 1


def collect_answers(
    corpus: Sequence[LabeledDocument], files_dir: Path, clients: Clients
) -> dict[str, tuple[Answer, Answer | None]]:
    haiku, sonnet = SYSTEMS_BY_KEY["haiku"], SYSTEMS_BY_KEY["sonnet"]
    answers: dict[str, tuple[Answer, Answer | None]] = {}
    for document in corpus:
        source = document_input(document, files_dir)
        first = answer(haiku, clients, source)
        unsure = needs_second_opinion(gate(first.classification, first.extraction, ()))
        answers[document.doc_id] = (first, answer(sonnet, clients, source) if unsure else None)
    return answers


def measure(corpus: Sequence[LabeledDocument], clients: Clients) -> Metrics:
    with tempfile.TemporaryDirectory() as directory:
        files_dir = Path(directory)
        write_files(list(corpus), files_dir)
        answers = collect_answers(corpus, files_dir, clients)

    def decide(doc_id: str, booked: Collection[str]) -> Decision | None:
        first, second = answers[doc_id]
        return staged(first, lambda: second or first, booked)

    return score("haiku>sonnet", "Quality check", decide, corpus)


def load_baseline(path: Path) -> int:
    return int(json.loads(path.read_text(encoding="utf-8"))["route_correct"])


def save_baseline(metrics: Metrics, path: Path) -> None:
    path.write_text(json.dumps({"route_correct": metrics.route_correct}) + "\n", encoding="utf-8")


def verify(metrics: Metrics, baseline_correct: int) -> None:
    if metrics.wrongly_approved > 0:
        raise BelegerfassungError(f"{metrics.wrongly_approved} faulty invoices would be booked")
    if metrics.route_correct < baseline_correct - ALLOWED_DROP:
        raise BelegerfassungError(
            f"{metrics.route_correct} of {metrics.documents} documents routed correctly, "
            f"baseline is {baseline_correct}"
        )
