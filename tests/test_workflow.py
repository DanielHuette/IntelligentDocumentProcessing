from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from belegerfassung.cli import main
from belegerfassung.domain import Classification
from belegerfassung.parsing import extraction_from_payload, parse_amount
from belegerfassung.rules import gate, needs_second_opinion
from belegerfassung.samples import FRESH_NUMBERS
from belegerfassung.workflow import (
    CHECK_WORKFLOW_ID,
    MAX_CHARACTERS,
    MAX_UPLOAD_BYTES,
    RESPONSE_JS,
    build_workflows,
    check_workflow,
    gate_js,
    intake_js,
    record_js,
    request_js,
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
    for code in (gate_js(), intake_js(), request_js(), record_js()):
        assert "__" not in code.replace("__proto__", "")


def test_node_expressions_point_at_existing_nodes() -> None:
    workflow = check_workflow()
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
    script = RESPONSE_HARNESS.replace("CODE", json.dumps(RESPONSE_JS)).replace(
        "ROW", json.dumps(row)
    )
    assert run_node(script) == [
        "Sicherheit bei der Dokumentart 0.70",
        "Sicherheit beim Lieferanten 0.60",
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
