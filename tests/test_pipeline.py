from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
import respx

from belegerfassung import benchmark
from belegerfassung.benchmark import (
    answer_from_record,
    answer_record,
    load_records,
    run_system,
    spent_usd,
)
from belegerfassung.config import Settings
from belegerfassung.corpus.files import DocumentInput
from belegerfassung.domain import Classification, Extraction, LabeledDocument, Route
from belegerfassung.errors import (
    BelegerfassungError,
    ConfigError,
    ProviderError,
    ResponseFormatError,
)
from belegerfassung.providers.base import Usage
from belegerfassung.providers.clients import ANTHROPIC_URL, OPENROUTER_URL
from belegerfassung.report import (
    escalating,
    evaluate,
    load_answers,
    score,
    single,
    unanimous,
    write_report,
)
from belegerfassung.systems import (
    ANTHROPIC_PRICES,
    SYSTEMS_BY_KEY,
    Answer,
    Clients,
    Price,
    SystemSpec,
    answer,
    staged,
)

CHEAP = Decimal("0.001")


def plenty() -> Decimal:
    return Decimal(1)


def truthful(document: LabeledDocument, cost: Decimal = CHEAP) -> Answer:
    truth = document.truth
    amounts = truth.amounts
    return Answer(
        Classification(
            truth.document_type.value,
            1.0,
            truth.vendor_key,
            1.0,
            1.0 if truth.formally_complete else 0.0,
        ),
        Extraction(
            None,
            truth.invoice_number,
            None,
            amounts.net if amounts else None,
            amounts.tax_rate * 100 if amounts else None,
            amounts.tax if amounts else None,
            amounts.gross if amounts else None,
            "ok",
        ),
        100.0,
        cost,
    )


def unsure(found: Answer) -> Answer:
    return replace(found, classification=replace(found.classification, vendor_confidence=0.5))


def write_answers(raw: Path, key: str, answers: dict[str, Answer]) -> None:
    raw.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(answer_record(doc_id, a)) for doc_id, a in answers.items()]
    (raw / f"{key}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def oracle(monkeypatch: pytest.MonkeyPatch, corpus: list[LabeledDocument]) -> set[str]:
    by_text = {d.text: d for d in corpus}
    failing: set[str] = set()

    def fake_answer(_spec: SystemSpec, _clients: Clients, source: DocumentInput) -> Answer:
        document = by_text[source.text or ""]
        if document.doc_id in failing:
            raise ProviderError("boom")
        return truthful(document)

    monkeypatch.setattr(benchmark, "answer", fake_answer)
    return failing


@pytest.fixture
def text_corpus(corpus: list[LabeledDocument]) -> list[LabeledDocument]:
    unique = {d.text: d for d in corpus}
    return [d for d in corpus if d.channel.value == "text" and unique[d.text] is d][:20]


def test_price_cost() -> None:
    assert Price(Decimal("1"), Decimal("2")).cost(Usage(1_000_000, 500_000)) == Decimal("2")
    assert ANTHROPIC_PRICES["claude-haiku-5-5"].input == Decimal("0.10")


@pytest.mark.parametrize(
    ("method", "name"), [("anthropic", "ANTHROPIC"), ("openrouter", "OPENROUTER")]
)
def test_clients_require_credentials(method: str, name: str) -> None:
    clients = Clients(Settings(_env_file=None))
    try:
        with pytest.raises(ConfigError, match=f"{name}_API_KEY"):
            getattr(clients, method)()
    finally:
        clients.close()


PAYLOAD = (
    '{"document_type": "invoice", "document_type_confidence": 0.9, "vendor_key": "telekom", '
    '"vendor_confidence": 0.9, "formally_complete_probability": 0.9, "gross": 119}'
)


@respx.mock
def test_anthropic_answer_is_priced_from_tokens(settings: Settings) -> None:
    respx.post(ANTHROPIC_URL).respond(
        json={"content": [{"text": PAYLOAD}], "usage": {"input_tokens": 1000, "output_tokens": 200}}
    )
    clients = Clients(settings)
    try:
        result = answer(SYSTEMS_BY_KEY["haiku"], clients, DocumentInput(text="x"))
    finally:
        clients.close()
    assert result.cost_usd == Decimal("0.0002")
    assert result.extraction.gross == Decimal("119.00")


@respx.mock
def test_openrouter_answer_uses_billed_cost(settings: Settings) -> None:
    respx.post(OPENROUTER_URL).respond(
        json={"choices": [{"message": {"content": PAYLOAD}}], "usage": {"cost": 0.0042}}
    )
    clients = Clients(settings)
    try:
        result = answer(SYSTEMS_BY_KEY["gemma"], clients, DocumentInput(text="x"))
    finally:
        clients.close()
    assert result.cost_usd == Decimal("0.0042")


@respx.mock
def test_openrouter_answer_without_cost_fails(settings: Settings) -> None:
    respx.post(OPENROUTER_URL).respond(json={"choices": [{"message": {"content": PAYLOAD}}]})
    clients = Clients(settings)
    try:
        with pytest.raises(ResponseFormatError, match="no cost"):
            answer(SYSTEMS_BY_KEY["gemma"], clients, DocumentInput(text="x"))
    finally:
        clients.close()


def test_run_system_is_resumable(
    tmp_path: Path, text_corpus: list[LabeledDocument], oracle: set[str], settings: Settings
) -> None:
    spec = SYSTEMS_BY_KEY["gemma"]
    oracle.add(text_corpus[0].doc_id)
    clients = Clients(settings)
    try:
        run_system(spec, text_corpus, tmp_path, clients, tmp_path, concurrency=3, money_left=plenty)
        assert "error" in load_records(tmp_path / "gemma.jsonl")[text_corpus[0].doc_id]
        oracle.clear()
        answered = run_system(
            spec, text_corpus, tmp_path, clients, tmp_path, concurrency=3, money_left=plenty
        )
    finally:
        clients.close()
    records = load_records(tmp_path / "gemma.jsonl")
    assert answered == 1
    assert len(records) == len(text_corpus)
    assert all(answer_from_record(r) is not None for r in records.values())


def test_run_system_stops_at_budget(
    tmp_path: Path, text_corpus: list[LabeledDocument], oracle: set[str], settings: Settings
) -> None:
    del oracle
    clients = Clients(settings)
    try:
        with pytest.raises(BelegerfassungError, match="gemma stopped after 4"):
            run_system(
                SYSTEMS_BY_KEY["gemma"],
                text_corpus,
                tmp_path,
                clients,
                tmp_path,
                concurrency=2,
                money_left=lambda: Decimal("0.004") - spent_usd(tmp_path, "OpenRouter"),
            )
    finally:
        clients.close()
    assert len(load_records(tmp_path / "gemma.jsonl")) == 4


def test_spent_usd_counts_only_the_provider(tmp_path: Path, corpus: list[LabeledDocument]) -> None:
    write_answers(tmp_path, "gemma", {d.doc_id: truthful(d) for d in corpus[:3]})
    write_answers(tmp_path, "haiku", {d.doc_id: truthful(d) for d in corpus[:5]})
    assert spent_usd(tmp_path, "OpenRouter") == Decimal("0.003")
    assert spent_usd(tmp_path, "Anthropic") == Decimal("0.005")


def test_staged_asks_second_model_only_when_unsure(corpus: list[LabeledDocument]) -> None:
    invoice = next(d for d in corpus if d.truth.route == Route.APPROVED)
    confident, second = truthful(invoice), truthful(invoice, Decimal("0.01"))
    asked: list[bool] = []

    def ask() -> Answer:
        asked.append(True)
        return second

    sure = staged(confident, ask, set())
    assert (sure.answer, sure.gate.route, asked) == (confident, Route.APPROVED, [])
    doubtful = staged(unsure(confident), ask, set())
    assert (doubtful.answer, doubtful.gate.route, asked) == (second, Route.APPROVED, [True])
    assert doubtful.cost_usd == Decimal("0.011")
    assert doubtful.latency_ms == 200.0


def test_staged_does_not_escalate_hard_failures(corpus: list[LabeledDocument]) -> None:
    quote = next(d for d in corpus if d.truth.document_type.value == "quote")
    doubtful = unsure(truthful(quote))
    result = staged(doubtful, lambda: pytest.fail("second model asked"), set())
    assert result.answer is doubtful


def test_perfect_answers_score_perfectly(corpus: list[LabeledDocument]) -> None:
    answers: dict[str, Answer | None] = {d.doc_id: truthful(d) for d in corpus}
    metrics = score("oracle", "Oracle", single(answers), corpus)
    assert metrics.route_accuracy == 100.0
    assert (metrics.wrongly_approved, metrics.needless_reviews, metrics.failures) == (0, 0, 0)
    assert metrics.gross_accuracy == 100.0
    assert metrics.cost_per_1000_usd == pytest.approx(1.0)


def test_missing_answers_count_as_failures(corpus: list[LabeledDocument]) -> None:
    metrics = score("none", "None", single({}), corpus)
    expected = sum(d.truth.route == Route.NEEDS_REVIEW for d in corpus) / len(corpus)
    assert metrics.failures == len(corpus)
    assert metrics.route_accuracy == pytest.approx(round(100 * expected, 1))


def test_escalation_repairs_unsure_first_model(corpus: list[LabeledDocument]) -> None:
    doubtful: dict[str, Answer | None] = {d.doc_id: unsure(truthful(d)) for d in corpus}
    perfect: dict[str, Answer | None] = {d.doc_id: truthful(d, Decimal("0.01")) for d in corpus}
    alone = score("a", "A", single(doubtful), corpus)
    together = score("a>b", "A>B", escalating(doubtful, perfect), corpus)
    assert alone.needless_reviews > 0
    assert together.route_accuracy == 100.0
    assert together.cost_per_1000_usd > alone.cost_per_1000_usd


def test_unanimous_needs_both_approvals(corpus: list[LabeledDocument]) -> None:
    perfect: dict[str, Answer | None] = {d.doc_id: truthful(d) for d in corpus}
    doubtful: dict[str, Answer | None] = {d.doc_id: unsure(truthful(d)) for d in corpus}
    metrics = score("a+b", "A+B", unanimous(perfect, doubtful), corpus)
    assert metrics.wrongly_approved == 0
    assert metrics.needless_reviews == sum(d.truth.route == Route.APPROVED for d in corpus)


def test_report_lists_singles_combinations_and_production(
    tmp_path: Path, corpus: list[LabeledDocument]
) -> None:
    raw = tmp_path / "raw"
    write_answers(raw, "haiku", {d.doc_id: unsure(truthful(d)) for d in corpus})
    write_answers(raw, "sonnet", {d.doc_id: truthful(d, Decimal("0.01")) for d in corpus})
    specs = [SYSTEMS_BY_KEY["haiku"], SYSTEMS_BY_KEY["sonnet"]]
    singles, combinations = evaluate(specs, corpus, raw)
    assert [m.key for m in singles] == ["sonnet", "haiku"]
    assert {m.key for m in combinations} == {"haiku>sonnet", "sonnet>haiku", "haiku+sonnet"}
    assert load_answers(raw, "haiku")[corpus[0].doc_id] is not None
    write_report(singles, combinations, corpus, {"Anthropic": "0.1"}, tmp_path)
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["production"]["key"] == "haiku>sonnet"
    assert summary["corpus"]["documents"] == len(corpus)
    assert "Beste Kombinationen" in (tmp_path / "benchmark.de.md").read_text(encoding="utf-8")
