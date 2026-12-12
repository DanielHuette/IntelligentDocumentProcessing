from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from belegerfassung.corpus import generate_corpus, load_corpus, write_corpus
from belegerfassung.corpus.files import (
    DocumentInput,
    document_input,
    pdf_text,
    render_pdf,
    write_files,
)
from belegerfassung.domain import (
    Channel,
    Defect,
    DocumentFormat,
    DocumentType,
    LabeledDocument,
    Route,
)
from belegerfassung.vendors import german_iban


def test_corpus_is_reproducible() -> None:
    first, second = generate_corpus(60, 7), generate_corpus(60, 7)
    assert [d.text for d in first] == [d.text for d in second]


def test_corpus_rejects_tiny_sizes() -> None:
    with pytest.raises(ValueError, match="at least 50"):
        generate_corpus(10)


def test_corpus_covers_every_type_format_and_defect(corpus: list[LabeledDocument]) -> None:
    assert len(corpus) == 250
    assert len({d.doc_id for d in corpus}) == 250
    assert {d.truth.document_type for d in corpus} == set(DocumentType)
    assert {d.document_format for d in corpus} == set(DocumentFormat)
    defects = Counter(d for doc in corpus for d in doc.truth.defects)
    assert set(defects) == set(Defect)


def test_only_clean_known_invoices_are_approved(corpus: list[LabeledDocument]) -> None:
    for document in corpus:
        truth = document.truth
        expected = truth.document_type == DocumentType.INVOICE and not truth.defects
        assert (truth.route == Route.APPROVED) == expected


def test_clean_invoice_totals_add_up(corpus: list[LabeledDocument]) -> None:
    for document in corpus:
        truth = document.truth
        if truth.route == Route.APPROVED and truth.amounts is not None:
            a = truth.amounts
            assert a.net + a.tax == a.gross


def test_duplicates_follow_their_originals(corpus: list[LabeledDocument]) -> None:
    positions = {d.text: i for i, d in reversed(list(enumerate(corpus)))}
    for index, document in enumerate(corpus):
        if Defect.DUPLICATE in document.truth.defects:
            assert positions[document.text] < index


def test_corpus_round_trip(tmp_path: Path) -> None:
    documents = generate_corpus(60, 3)
    path = tmp_path / "corpus.jsonl"
    write_corpus(documents, path)
    assert list(load_corpus(path)) == documents


def test_german_iban_has_valid_check_digits() -> None:
    iban = german_iban("37010050", "248586505").replace(" ", "")
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(c, 36)) for c in rearranged)
    assert int(digits) % 97 == 1


@pytest.mark.parametrize(("bank", "account"), [("123", "1"), ("12345678", "12345678901")])
def test_german_iban_rejects_bad_input(bank: str, account: str) -> None:
    with pytest.raises(ValueError, match="must have"):
        german_iban(bank, account)


def test_corpus_uses_every_channel(corpus: list[LabeledDocument]) -> None:
    assert {d.channel for d in corpus} == set(Channel)
    for document in corpus:
        if document.document_format in (DocumentFormat.XRECHNUNG, DocumentFormat.OCR):
            assert document.channel == Channel.TEXT


def test_files_exist_only_for_pdf_and_scan(tmp_path: Path) -> None:
    documents = generate_corpus(60, 5)
    written = write_files(documents, tmp_path)
    expected = sum(d.channel != Channel.TEXT for d in documents)
    assert written == expected == len(list(tmp_path.iterdir()))


def test_pdf_text_keeps_the_document_readable(tmp_path: Path) -> None:
    document = next(d for d in generate_corpus(60, 5) if d.channel == Channel.PDF)
    write_files([document], tmp_path)
    source = document_input(document, tmp_path)
    assert source.jpeg is None
    assert source.text is not None
    first_line = document.text.splitlines()[0].strip()
    assert first_line[:40] in source.text


def test_scans_are_reproducible_jpegs(tmp_path: Path) -> None:
    document = next(d for d in generate_corpus(60, 5) if d.channel == Channel.SCAN)
    write_files([document], tmp_path / "a")
    write_files([document], tmp_path / "b")
    first = document_input(document, tmp_path / "a")
    assert first.text is None
    assert first.jpeg is not None
    assert first.jpeg[:3] == b"\xff\xd8\xff"
    assert first.jpeg == document_input(document, tmp_path / "b").jpeg


def test_text_documents_need_no_file(tmp_path: Path) -> None:
    document = next(d for d in generate_corpus(60, 5) if d.channel == Channel.TEXT)
    assert document_input(document, tmp_path) == DocumentInput(text=document.text)


def test_long_lines_are_wrapped_in_pdf() -> None:
    text = "A" * 250
    assert "A" * 100 in pdf_text(render_pdf(text))
