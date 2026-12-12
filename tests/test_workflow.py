from __future__ import annotations

import base64
import json
import shutil
import subprocess
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from belegerfassung.cli import main
from belegerfassung.corpus.stacks import SAMPLE_PAGES, SAMPLE_STACK_ID, stack_pdf
from belegerfassung.domain import Channel, Classification, LabeledStack
from belegerfassung.errors import ResponseFormatError
from belegerfassung.parsing import extraction_from_payload, parse_amount, stack_parts_from_payload
from belegerfassung.rules import (
    decide_stack,
    gate,
    needs_second_opinion,
    stack_needs_second_opinion,
)
from belegerfassung.samples import FRESH_NUMBERS
from belegerfassung.workflow import (
    CHECK_WORKFLOW_ID,
    MAX_CHARACTERS,
    MAX_STACK_BYTES,
    MAX_STACK_PAGES,
    MAX_UPLOAD_BYTES,
    build_workflows,
    gate_js,
    intake_js,
    record_js,
    request_js,
    response_js,
    stack_intake_js,
    stack_record_js,
    stack_request_js,
    stack_response_js,
    stack_rules_js,
)

NODE = shutil.which("node")


def run_node(script: str) -> Any:
    output = subprocess.run(
        [NODE or "node", "-e", script], capture_output=True, text=True, check=True
    )
    return json.loads(output.stdout)


@pytest.mark.parametrize("workflow", build_workflows(), ids=lambda w: w["id"])
def test_workflow_connections_reference_existing_nodes(workflow: dict[str, Any]) -> None:
    names = [node["name"] for node in workflow["nodes"]]
    assert len(names) == len(set(names))
    for source, outputs in workflow["connections"].items():
        assert source in names
        for output in outputs["main"]:
            assert all(link["node"] in names for link in output)


def test_workflows_reference_credentials_without_secrets() -> None:
    text = json.dumps(build_workflows())
    assert "Belegerfassung Datenbank" in text
    assert "Belegerfassung Anthropic" in text
    assert "sk-ant" not in text
    assert "password" not in text


def test_generated_code_has_no_placeholders() -> None:
    generated = (
        gate_js(),
        intake_js(),
        request_js(),
        record_js(),
        stack_rules_js(),
        stack_intake_js(),
        stack_request_js(),
        stack_record_js(),
        stack_response_js(),
    )
    for code in generated:
        assert "__" not in code.replace("__proto__", "")


@pytest.mark.parametrize("workflow", build_workflows(), ids=lambda w: w["id"])
def test_node_expressions_point_at_existing_nodes(workflow: dict[str, Any]) -> None:
    names = {node["name"] for node in workflow["nodes"]}
    text = json.dumps(workflow, ensure_ascii=False)
    referenced = {part.split("')")[0] for part in text.split("$('")[1:]}
    assert referenced <= names


GATE_CASES = [
    (
        Classification("invoice", 0.99, "telekom", 0.99, 0.95),
        {"invoice_number": "1", "net": 100, "tax_rate": 19, "tax": 19, "gross": 119},
    ),
    (
        Classification("invoice", 0.99, "telekom", 0.99, 0.95),
        {"invoice_number": "1", "net": "100,00", "tax_rate": "19 %", "tax": 19, "gross": 128},
    ),
    (
        Classification("invoice", 0.99, "aws", 0.99, 0.95),
        {"invoice_number": "1", "net": 100, "tax_rate": 16, "tax": 16, "gross": 116},
    ),
    (
        Classification("invoice", 0.70, "telekom", 0.6, 0.3),
        {"invoice_number": "7", "net": 100, "tax_rate": 7, "tax": 7, "gross": 107},
    ),
    (
        Classification("invoice", 0.70, "unknown", 0.2, 0.3),
        {"invoice_number": None, "net": None, "tax_rate": None, "tax": None, "gross": None},
    ),
    (Classification("quote", 0.99, "aws", 0.99, 0.1), {}),
]


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(("classification", "raw"), GATE_CASES)
def test_javascript_gate_matches_python(
    classification: Classification, raw: dict[str, Any]
) -> None:
    script = (
        gate_js()
        + f"\nconst d = gate({json.dumps(asdict(classification))}, {json.dumps(raw)});"
        + "\nconsole.log(JSON.stringify({...d, second: needsSecondOpinion(d)}));"
    )
    javascript = run_node(script)
    python = gate(classification, extraction_from_payload({**raw, "summary": ""}), set())
    assert javascript["route"] == python.route.value
    assert javascript["reasons"] == list(python.reasons)
    assert javascript["second"] == needs_second_opinion(python)


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    "raw",
    ["1.234", "1,234", "1.234.567", "1.23", "12,3456", "1,234,567.89", "1.234,56 €", "-12.40"],
)
def test_javascript_reads_amounts_like_python(raw: str) -> None:
    javascript = run_node(
        gate_js() + f"\nconsole.log(JSON.stringify(parseAmount({json.dumps(raw)})));"
    )
    assert Decimal(str(javascript)).quantize(Decimal("0.01")) == parse_amount(raw)


RESPONSE_HARNESS = """
const respond = new Function('$', '$input', CODE);
const row = ROW;
const items = respond(() => ({ first: () => ({ json: { row } }) }), { first: () => ({}) });
console.log(JSON.stringify(items[0].json.reasons));
"""


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
def test_review_reasons_are_shown_in_german() -> None:
    classification = Classification("invoice", 0.70, "telekom", 0.6, 0.3)
    extraction = extraction_from_payload(
        {"invoice_number": "1", "net": 100, "tax_rate": 19, "tax": 19, "gross": 128, "summary": ""}
    )
    reasons = list(gate(classification, extraction, set()).reasons)
    row = {"status": "needs_review", "review_reasons": reasons, "document_type": "invoice"}
    script = RESPONSE_HARNESS.replace("CODE", json.dumps(response_js())).replace(
        "ROW", json.dumps(row)
    )
    assert run_node(script) == [
        "Sicherheit bei der Dokumentart 0.70",
        "Sicherheit beim Absender 0.60",
        "Pflichtangaben der Rechnung unvollständig (Wahrscheinlichkeit 0.30)",
        "Netto 100.00 + Steuer 19.00 ergibt nicht Brutto 128.00",
    ]


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
def test_javascript_reads_anthropic_answers() -> None:
    body = {
        "content": [
            {
                "text": 'Here: {"document_type": "invoice", "document_type_confidence": 2, '
                '"vendor_key": "nobody", "vendor_confidence": "x", '
                '"formally_complete_probability": 0.9}'
            }
        ],
        "usage": {"input_tokens": 3},
    }
    result = run_node(gate_js() + f"\nconsole.log(JSON.stringify(readAnswer({json.dumps(body)})));")
    assert result["classification"] == {
        "document_type": "invoice",
        "document_type_confidence": 1,
        "vendor_key": "unknown",
        "vendor_confidence": 0,
        "formally_complete_probability": 0.9,
    }
    assert run_node(gate_js() + "\nconsole.log(JSON.stringify(readAnswer({content: []})));") is None


def test_cli_writes_corpus_and_workflows(tmp_path: Path) -> None:
    assert (
        main(
            [
                "corpus",
                "--size",
                "60",
                "--out",
                str(tmp_path / "c.jsonl"),
                "--files",
                str(tmp_path / "f"),
            ]
        )
        == 0
    )
    assert main(["workflow", "--out", str(tmp_path / "n8n")]) == 0
    assert len((tmp_path / "c.jsonl").read_text(encoding="utf-8").splitlines()) == 60
    assert any((tmp_path / "f").iterdir())
    assert json.loads((tmp_path / "n8n" / f"{CHECK_WORKFLOW_ID}.json").read_text(encoding="utf-8"))[
        "nodes"
    ]


def test_cli_rejects_unknown_systems(tmp_path: Path) -> None:
    assert main(["benchmark", "--systems", "nope", "--env-file", str(tmp_path / ".env")]) == 1


def test_committed_workflows_match_the_code() -> None:
    for workflow in build_workflows():
        committed = Path("n8n") / f"{workflow['id']}.json"
        assert json.loads(committed.read_text(encoding="utf-8")) == workflow


INTAKE_HARNESS = """
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const intake = new AsyncFunction('$input', CODE);
const helpers = {
  prepareBinaryData: async (buffer, fileName, mimeType) =>
    ({ fileName, mimeType, bytes: buffer.length }),
};
let raw = '';
process.stdin.on('data', (chunk) => { raw += chunk; });
process.stdin.on('end', async () => {
  const body = JSON.parse(raw);
  const items = await intake.call({ helpers }, { first: () => ({ json: { body } }) });
  console.log(JSON.stringify(items[0]));
});
"""


def run_intake(body: dict[str, Any]) -> dict[str, Any]:
    script = INTAKE_HARNESS.replace("CODE", json.dumps(intake_js()))
    output = subprocess.run(
        [NODE or "node", "-e", script],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        check=True,
    )
    item: dict[str, Any] = json.loads(output.stdout)
    return item


def base64_of(byte_count: int) -> str:
    return "A" * ((byte_count * 4 + 2) // 3)


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"kind": "text", "text": "x" * MAX_CHARACTERS}, None),
        ({"kind": "text", "text": "x" * (MAX_CHARACTERS + 1)}, "länger als"),
        ({"kind": "text", "text": "   "}, "Rechnungstext"),
        ({"kind": "image", "data": "AAAA", "media_type": "image/png"}, None),
        ({"kind": "image", "data": "AAAA", "media_type": "image/bmp"}, "JPG, PNG"),
        ({"kind": "pdf", "data": ""}, "leer"),
        ({"kind": "pdf", "data": base64_of(MAX_UPLOAD_BYTES)}, None),
        ({"kind": "pdf", "data": base64_of(MAX_UPLOAD_BYTES + 1)}, "5 MB"),
        ({"kind": "sample", "sample": "nope"}, "Beispiel"),
        ({"kind": "video"}, "Datei hochladen"),
    ],
)
def test_intake_checks_every_input(body: dict[str, Any], problem: str | None) -> None:
    item = run_intake(body)["json"]
    if problem is None:
        assert item["valid"] is True
        assert item["problem"] is None
    else:
        assert item["valid"] is False
        assert problem in item["problem"]


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
def test_intake_turns_pdfs_into_binary_data() -> None:
    item = run_intake({"kind": "pdf", "data": base64_of(30), "session": "a b/c-1"})
    assert item["binary"]["datei"] == {
        "fileName": "upload.pdf",
        "mimeType": "application/pdf",
        "bytes": 30,
    }
    assert item["json"]["session"] == "abc-1"


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
def test_intake_gives_the_clean_sample_a_fresh_invoice_number() -> None:
    item = run_intake({"kind": "sample", "sample": "telekom"})["json"]
    number = FRESH_NUMBERS["telekom"]
    assert number not in item["text"]
    assert number[:-5] in item["text"]
    assert item["source"] == "sample:telekom"


def stack_entry(first: int, last: int, **fields: Any) -> dict[str, Any]:
    return {
        "first_page": first,
        "last_page": last,
        "document_type": "delivery_note",
        "document_type_confidence": 0.99,
        "vendor_key": "aws",
        "vendor_confidence": 0.99,
        "formally_complete_probability": 0.1,
        **fields,
    }


INVOICE_FIELDS = {
    "document_type": "invoice",
    "formally_complete_probability": 0.95,
    "net": 100,
    "tax_rate": 19,
    "tax": 19,
    "gross": 119,
}
STACK_CASES = [
    ([stack_entry(1, 2), stack_entry(3, 3, **INVOICE_FIELDS, invoice_number="R 1")], 3),
    (
        [
            stack_entry(1, 1, **INVOICE_FIELDS, invoice_number="R 1"),
            stack_entry(2, 2, **INVOICE_FIELDS, invoice_number="r1"),
        ],
        2,
    ),
    ([stack_entry(1, 1), stack_entry(3, 3)], 3),
    ([stack_entry(1, 1, document_type_confidence=0.6)], 1),
    ([stack_entry(1, 1, vendor_key="nobody")], 1),
    ([stack_entry(1, 1, document_type="fraudulent_invoice")], 1),
    ([stack_entry(1, 1, document_type="memo")], 1),
    ([stack_entry(1, 1, **{**INVOICE_FIELDS, "gross": 130}, invoice_number="7")], 1),
    ([stack_entry(1, 1, **INVOICE_FIELDS, invoice_number="7", vendor_confidence=0.5)], 1),
]


def anthropic_body(payload: object) -> dict[str, Any]:
    return {"content": [{"text": json.dumps(payload)}], "usage": {"input_tokens": 5}}


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(("entries", "page_count"), STACK_CASES)
def test_javascript_stack_rules_match_python(
    entries: list[dict[str, Any]], page_count: int
) -> None:
    body = anthropic_body({"documents": entries})
    script = (
        stack_rules_js()
        + f"\nconst stack = readStack({json.dumps(body)});"
        + f"\nconsole.log(JSON.stringify({{decisions: decideStack(stack.parts, {page_count}),"
        + f" second: stackNeedsSecondOpinion(stack.parts, {page_count})}}));"
    )
    javascript = run_node(script)
    parts = stack_parts_from_payload({"documents": entries})
    python = decide_stack(parts, page_count, ())
    assert [d["route"] for d in javascript["decisions"]] == [r.route.value for r in python]
    assert [d["reasons"] for d in javascript["decisions"]] == [list(r.reasons) for r in python]
    assert javascript["second"] == stack_needs_second_opinion(parts, page_count)


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"documents": []},
        {"documents": [["1"]]},
        {"documents": [{"first_page": "1", "last_page": 1, "document_type": "invoice"}]},
        {"documents": [{"first_page": True, "last_page": 1, "document_type": "invoice"}]},
        {"documents": [{"first_page": 1.5, "last_page": 2, "document_type": "invoice"}]},
        {"documents": [{"first_page": 1, "last_page": 1}]},
    ],
)
def test_javascript_rejects_the_stack_answers_python_rejects(payload: dict[str, Any]) -> None:
    script = (
        stack_rules_js()
        + f"\nconsole.log(JSON.stringify(readStack({json.dumps(anthropic_body(payload))})));"
    )
    assert run_node(script) is None
    with pytest.raises(ResponseFormatError):
        stack_parts_from_payload(payload)


STACK_INTAKE_HARNESS = """
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const intake = new AsyncFunction('$input', CODE);
let raw = '';
process.stdin.on('data', (chunk) => { raw += chunk; });
process.stdin.on('end', async () => {
  const body = JSON.parse(raw);
  const items = await intake({ first: () => ({ json: { body } }) });
  console.log(JSON.stringify(items[0].json));
});
"""


def run_stack_intake(body: dict[str, Any]) -> dict[str, Any]:
    script = STACK_INTAKE_HARNESS.replace("CODE", json.dumps(stack_intake_js()))
    output = subprocess.run(
        [NODE or "node", "-e", script],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        check=True,
    )
    item: dict[str, Any] = json.loads(output.stdout)
    return item


def pdf_of(pages: int, channel: Channel = Channel.PDF) -> str:
    stack = LabeledStack("t", channel, tuple(f"Seite {n}" for n in range(1, pages + 1)), ())
    return base64.b64encode(stack_pdf(stack)).decode("ascii")


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    ("body", "problem", "pages"),
    [
        ({"kind": "pdf", "data": pdf_of(1)}, None, 1),
        ({"kind": "pdf", "data": pdf_of(MAX_STACK_PAGES)}, None, MAX_STACK_PAGES),
        ({"kind": "pdf", "data": pdf_of(MAX_STACK_PAGES + 1)}, "erlaubt sind", MAX_STACK_PAGES + 1),
        ({"kind": "pdf", "data": pdf_of(2, Channel.SCAN)}, None, 2),
        ({"kind": "pdf", "data": ""}, "leer", 0),
        ({"kind": "pdf", "data": base64.b64encode(b"%PDF-1.4 nothing").decode()}, "zählen", 0),
        ({"kind": "pdf", "data": base64.b64encode(b"GIF89a /Type /Page").decode()}, "als PDF", 1),
        ({"kind": "pdf", "data": base64_of(MAX_STACK_BYTES + 1)}, "MB", 0),
        ({"kind": "sample", "sample": SAMPLE_STACK_ID}, None, SAMPLE_PAGES),
        ({"kind": "sample", "sample": "nope"}, "Beispielstapel", 0),
        ({"kind": "text"}, "PDF hochladen", 0),
    ],
)
def test_stack_intake_counts_pages_and_checks_limits(
    body: dict[str, Any], problem: str | None, pages: int
) -> None:
    item = run_stack_intake({**body, "session": "x"})
    assert item["pages"] == pages
    if problem is None:
        assert item["valid"] is True
    else:
        assert item["valid"] is False
        assert problem in item["problem"]


STACK_RESPONSE_HARNESS = """
const record = new Function('$', '$input', RECORD);
const respond = new Function('$', '$input', RESPONSE);
const nodes = NODES;
const executed = new Set(Object.keys(nodes));
const $ = (name) => ({ first: () => ({ json: nodes[name] }), isExecuted: executed.has(name) });
const built = record($, {})[0].json;
nodes['Datensätze bauen'] = built;
const answer = respond($, { first: () => ({ json: { stored: STORED } }) })[0].json;
console.log(JSON.stringify({ built, answer }));
"""


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
def test_stack_record_and_answer_take_sonnets_reading_and_the_stored_status() -> None:
    haiku = anthropic_body({"documents": [stack_entry(1, 3)]})
    sonnet = anthropic_body(
        {
            "documents": [
                stack_entry(1, 2, summary="Lieferschein."),
                stack_entry(3, 3, **INVOICE_FIELDS, invoice_number="R 9"),
            ]
        }
    )
    nodes = {
        "Eingang prüfen": {"session": "s", "source": "stack", "startedAt": 0},
        "Anfrage bauen": {"pageCount": 3},
        "Haiku liest": haiku,
        "Haiku entscheidet": {"first": None},
        "Sonnet liest nach": sonnet,
    }
    stored = {
        "stack_id": "id-1",
        "documents": [
            {"first_page": 1, "status": "filed", "review_reasons": []},
            {
                "first_page": 3,
                "status": "needs_review",
                "review_reasons": ["invoice already booked"],
            },
        ],
    }
    script = (
        STACK_RESPONSE_HARNESS.replace("RECORD", json.dumps(stack_record_js()))
        .replace("RESPONSE", json.dumps(stack_response_js()))
        .replace("NODES", json.dumps(nodes))
        .replace("STORED", json.dumps(stored))
    )
    result = run_node(script)
    documents = result["built"]["stack"]["documents"]
    assert [(d["first_page"], d["last_page"], d["status"]) for d in documents] == [
        (1, 2, "filed"),
        (3, 3, "approved"),
    ]
    assert result["built"]["stack"]["models"] == ["Claude Haiku 5.5", "Claude Sonnet 5.5"]
    answer = result["answer"]
    assert [d["pages"] for d in answer["documents"]] == ["1–2", "3"]
    assert answer["documents"][1]["status_label"] == "zur Prüfung"
    assert answer["documents"][1]["reasons"] == ["Rechnung ist bereits gebucht"]
    assert (answer["automatic"], answer["needs_review"], answer["customers"]) == (1, 1, 1)


@pytest.mark.skipif(NODE is None, reason="Node.js not installed")
@pytest.mark.parametrize(
    ("reason", "german"),
    [
        ("document type is fraudulent_invoice", "Dokumentart ist Verdacht auf Scheinrechnung"),
        ("document type is quote, not invoice", "Dokumentart ist Angebot, keine Rechnung"),
        ("page split unclear", "Seitentrennung unklar"),
    ],
)
def test_reasons_of_stacks_are_shown_in_german(reason: str, german: str) -> None:
    script = stack_response_js().split("const stack =")[0] + (
        f"\nconsole.log(JSON.stringify(german({json.dumps(reason)})));"
    )
    assert run_node(script) == german
