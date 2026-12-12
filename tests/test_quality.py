from __future__ import annotations

import json
from pathlib import Path

import pytest

from belegerfassung import deploy as deploy_module
from belegerfassung.deploy import write_status
from belegerfassung.errors import BelegerfassungError
from belegerfassung.quality import load_baseline, save_baseline, verify
from belegerfassung.report import Metrics


def metrics(correct: int, wrongly_approved: int = 0) -> Metrics:
    return Metrics(
        key="haiku>sonnet",
        label="Check",
        documents=50,
        failures=0,
        route_correct=correct,
        document_type_accuracy=100,
        vendor_accuracy=100,
        gross_accuracy=100,
        route_accuracy=correct * 2,
        wrongly_approved=wrongly_approved,
        needless_reviews=0,
        latency_p50_ms=1,
        latency_p95_ms=1,
        cost_per_1000_usd=1,
    )


def test_baseline_round_trip(tmp_path: Path) -> None:
    save_baseline(metrics(48), tmp_path / "baseline.json")
    assert load_baseline(tmp_path / "baseline.json") == 48


@pytest.mark.parametrize("correct", [47, 48, 50])
def test_quality_within_one_document_passes(correct: int) -> None:
    verify(metrics(correct), 48)


def test_quality_drop_of_two_documents_fails() -> None:
    with pytest.raises(BelegerfassungError, match="46 of 50"):
        verify(metrics(46), 48)


def test_any_wrong_booking_fails() -> None:
    with pytest.raises(BelegerfassungError, match="1 faulty"):
        verify(metrics(50, wrongly_approved=1), 48)


@pytest.mark.parametrize(
    ("passed", "message", "color"), [(True, "passed", "brightgreen"), (False, "failed", "red")]
)
def test_status_file_feeds_the_readme_badge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passed: bool, message: str, color: str
) -> None:
    monkeypatch.setattr(deploy_module, "WEB_DIR", tmp_path)
    write_status(passed, "0123456789abcdef")
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status == {
        "schemaVersion": 1,
        "label": "tests",
        "message": message,
        "color": color,
        "commit": "0123456789ab",
    }
