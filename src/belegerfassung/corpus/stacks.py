from __future__ import annotations

import io
import json
import random
from dataclasses import dataclass, replace
from pathlib import Path

from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from belegerfassung.corpus.content import Draft
from belegerfassung.corpus.files import render_pdf_pages, render_scan
from belegerfassung.corpus.generate import CorpusBuilder, ground_truth_from_json, ground_truth_json
from belegerfassung.corpus.render import render
from belegerfassung.domain import (
    UNKNOWN_VENDOR,
    Channel,
    Defect,
    DocumentFormat,
    DocumentType,
    GroundTruth,
    LabeledStack,
    Route,
    StackTruthPart,
)

SCAN_PAGE_SIZE = (1240, 1754)
SCAN_PAGE_LINES = 70
SCAN_PDF_JPEG_QUALITY = 30
CONTINUATION_LINES = (10, 16)
NEVER_FILED = frozenset({DocumentType.FRAUDULENT_INVOICE})

ANNEX_TITLES: dict[DocumentType, tuple[str, ...]] = {
    DocumentType.CONTRACT: (
        "Anlage 1: Leistungsbeschreibung",
        "Anlage 2: Service Level Agreement",
        "Anlage 3: Vereinbarung zur Auftragsverarbeitung",
        "Anlage 4: Preisblatt",
        "Allgemeine Geschäftsbedingungen",
    ),
    DocumentType.INVOICE: ("Einzelnachweis zur Rechnung", "Leistungsnachweis"),
    DocumentType.QUOTE: ("Leistungsbeschreibung", "Allgemeine Geschäftsbedingungen"),
    DocumentType.ORDER_CONFIRMATION: ("Lieferumfang im Detail", "Allgemeine Lieferbedingungen"),
}
ANNEX_LINES = (
    "Die Leistungen werden werktags zwischen 8 und 17 Uhr erbracht.",
    "Störungen meldet der Auftraggeber über die bekannte Service-Rufnummer.",
    "Reaktionszeit bei Störungen der Priorität 1: vier Stunden.",
    "Änderungen des Leistungsumfangs bedürfen der Textform.",
    "Preise verstehen sich zuzüglich der gesetzlichen Umsatzsteuer.",
    "Zahlungsziel: 14 Tage nach Rechnungsdatum ohne Abzug.",
    "Der Auftragnehmer verarbeitet personenbezogene Daten nur auf Weisung.",
    "Unterauftragnehmer werden vorab in Textform benannt.",
    "Gerichtsstand ist der Sitz des Auftragnehmers.",
    "Es gilt das Recht der Bundesrepublik Deutschland.",
    "Mängel sind innerhalb von zehn Werktagen nach Lieferung anzuzeigen.",
    "Teillieferungen sind zulässig und werden gesondert berechnet.",
    "Die Ware bleibt bis zur vollständigen Bezahlung Eigentum des Lieferanten.",
    "Verbindungen und Leistungen im Abrechnungszeitraum laut Anlage.",
    "Einsatz am 14.09.2026, 2,5 Stunden, Techniker vor Ort.",
    "Einsatz am 21.09.2026, 1,0 Stunden, Fernwartung.",
)


@dataclass(frozen=True, slots=True)
class PartPlan:
    document_type: DocumentType
    pages: int = 1
    defect: Defect | None = None


SAMPLE_STACK_ID = "beispielstapel"
SAMPLE_SEED = 6464
SAMPLE_PLAN: tuple[PartPlan, ...] = (
    *(PartPlan(DocumentType.INVOICE) for _ in range(26)),
    *(PartPlan(DocumentType.INVOICE, pages=2) for _ in range(8)),
    PartPlan(DocumentType.INVOICE, defect=Defect.ARITHMETIC_ERROR),
    PartPlan(DocumentType.INVOICE, defect=Defect.WRONG_TAX_RATE),
    *(PartPlan(DocumentType.DELIVERY_NOTE) for _ in range(9)),
    *(PartPlan(DocumentType.CONTRACT, pages=5) for _ in range(5)),
    *(PartPlan(DocumentType.PAYMENT_REMINDER) for _ in range(4)),
    *(PartPlan(DocumentType.CREDIT_NOTE) for _ in range(3)),
    *(PartPlan(DocumentType.QUOTE, pages=3) for _ in range(2)),
    *(PartPlan(DocumentType.ORDER_CONFIRMATION, pages=3) for _ in range(2)),
    PartPlan(DocumentType.TERMINATION),
    PartPlan(DocumentType.PURCHASE_ORDER),
    PartPlan(DocumentType.FRAUDULENT_INVOICE),
)
SAMPLE_PAGES = sum(plan.pages for plan in SAMPLE_PLAN)

STACK_TYPE_WEIGHTS: dict[DocumentType, int] = {
    DocumentType.INVOICE: 40,
    DocumentType.DELIVERY_NOTE: 10,
    DocumentType.CONTRACT: 6,
    DocumentType.PAYMENT_REMINDER: 6,
    DocumentType.CREDIT_NOTE: 6,
    DocumentType.QUOTE: 6,
    DocumentType.ORDER_CONFIRMATION: 6,
    DocumentType.PURCHASE_ORDER: 5,
    DocumentType.TERMINATION: 4,
    DocumentType.RECEIPT: 4,
    DocumentType.FRAUDULENT_INVOICE: 4,
}
STACK_PAGE_CHOICES: dict[DocumentType, tuple[int, ...]] = {
    DocumentType.INVOICE: (1, 1, 1, 2),
    DocumentType.CONTRACT: (2, 3, 4, 5),
    DocumentType.QUOTE: (1, 2, 3),
    DocumentType.ORDER_CONFIRMATION: (1, 2),
}
STACK_DEFECTS: dict[Defect | None, int] = {
    None: 70,
    Defect.ARITHMETIC_ERROR: 8,
    Defect.WRONG_TAX_RATE: 6,
    Defect.MISSING_VAT_ID: 6,
    Defect.MISSING_INVOICE_NUMBER: 5,
    Defect.UNKNOWN_VENDOR: 5,
}
DUPLICATE_SHARE = 0.08
MEASUREMENT_SEED = 8181
MEASUREMENT_STACKS = 12
MEASUREMENT_PAGES = (20, 30)


def _filed_route(document_type: DocumentType, vendor_key: str) -> Route:
    if document_type in NEVER_FILED or vendor_key == UNKNOWN_VENDOR:
        return Route.NEEDS_REVIEW
    return Route.FILED


def _document_number(draft: Draft) -> str:
    for _, value in draft.fields:
        if any(char.isdigit() for char in value):
            return value
    return ""


def _continuation(draft: Draft, page: int, pages: int, rng: random.Random) -> str:
    titles = ANNEX_TITLES.get(draft.document_type, ("Fortsetzung",))
    title = titles[(page - 2) % len(titles)]
    header = (
        f"{draft.sender.name} · {draft.title} {_document_number(draft)} · Seite {page} von {pages}"
    )
    body = rng.sample(ANNEX_LINES, rng.randint(*CONTINUATION_LINES))
    return "\n".join([header, "", title.upper(), "", *body, ""])


def _pages_of(draft: Draft, text: str, pages: int, rng: random.Random) -> list[str]:
    if pages == 1:
        return [text]
    first = f"Seite 1 von {pages}\n{text}"
    return [first, *(_continuation(draft, page, pages, rng) for page in range(2, pages + 1))]


class StackBuilder(CorpusBuilder):
    def part(self, plan: PartPlan) -> tuple[list[str], GroundTruth]:
        fmt = DocumentFormat.PLAIN
        if plan.document_type == DocumentType.INVOICE:
            draft, truth = self._invoice(plan.defect, fmt)
        else:
            draft, vendor_key = self._other(plan.document_type, fmt)
            truth = GroundTruth(
                plan.document_type,
                vendor_key,
                False,
                None,
                draft.amounts if plan.document_type == DocumentType.CREDIT_NOTE else None,
                _filed_route(plan.document_type, vendor_key),
            )
        text = render(draft, fmt, self._rng)
        return _pages_of(draft, text, plan.pages, self._rng), truth

    def stack(self, stack_id: str, channel: Channel, plans: list[PartPlan]) -> LabeledStack:
        pages: list[str] = []
        parts: list[StackTruthPart] = []
        booked: set[str] = set()
        for plan in plans:
            part_pages, truth = self.part(plan)
            key = f"{truth.vendor_key}|{truth.invoice_number}"
            if truth.route == Route.APPROVED and key in booked:
                truth = replace(truth, route=Route.NEEDS_REVIEW, defects=(Defect.DUPLICATE,))
            elif truth.route == Route.APPROVED:
                booked.add(key)
            first = len(pages) + 1
            pages.extend(part_pages)
            parts.append(StackTruthPart(first, len(pages), truth))
        return LabeledStack(stack_id, channel, tuple(pages), tuple(parts))

    def page_target(self) -> int:
        return self._rng.randint(*MEASUREMENT_PAGES) - 1

    def random_plans(self, page_target: int) -> list[PartPlan]:
        plans: list[PartPlan] = []
        types, weights = list(STACK_TYPE_WEIGHTS), list(STACK_TYPE_WEIGHTS.values())
        defects, defect_weights = list(STACK_DEFECTS), list(STACK_DEFECTS.values())
        while sum(plan.pages for plan in plans) < page_target:
            document_type = self._rng.choices(types, weights)[0]
            pages = self._rng.choice(STACK_PAGE_CHOICES.get(document_type, (1,)))
            defect = None
            if document_type == DocumentType.INVOICE:
                defect = self._rng.choices(defects, defect_weights)[0]
            plans.append(PartPlan(document_type, pages, defect))
        return plans

    def with_duplicates(self, stack: LabeledStack) -> LabeledStack:
        clean = [
            index
            for index, part in enumerate(stack.parts)
            if part.truth.route == Route.APPROVED and part.first_page == part.last_page
        ]
        if not clean or self._rng.random() > DUPLICATE_SHARE * len(stack.parts):
            return stack
        original = stack.parts[self._rng.choice(clean)]
        copy_text = stack.pages[original.first_page - 1]
        duplicate = StackTruthPart(
            len(stack.pages) + 1,
            len(stack.pages) + 1,
            replace(original.truth, route=Route.NEEDS_REVIEW, defects=(Defect.DUPLICATE,)),
        )
        return replace(stack, pages=(*stack.pages, copy_text), parts=(*stack.parts, duplicate))


def sample_stack() -> LabeledStack:
    builder = StackBuilder(SAMPLE_SEED)
    plans = list(SAMPLE_PLAN)
    random.Random(SAMPLE_SEED).shuffle(plans)
    return builder.stack(SAMPLE_STACK_ID, Channel.SCAN, plans)


def measurement_stacks() -> list[LabeledStack]:
    builder = StackBuilder(MEASUREMENT_SEED)
    stacks: list[LabeledStack] = []
    for index in range(1, MEASUREMENT_STACKS + 1):
        channel = Channel.SCAN if index % 2 else Channel.PDF
        plans = builder.random_plans(builder.page_target())
        stack = builder.stack(f"stapel-{index:02d}", channel, plans)
        stacks.append(builder.with_duplicates(stack))
    return stacks


def _scan_page(text: str, rng: random.Random) -> bytes:
    lines = text.splitlines()
    padded = "\n".join(lines + [""] * max(0, SCAN_PAGE_LINES - len(lines)))
    content = Image.open(io.BytesIO(render_scan(padded, rng)))
    page = content.crop((0, 0, *SCAN_PAGE_SIZE))
    buffer = io.BytesIO()
    page.save(buffer, format="JPEG", quality=SCAN_PDF_JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def render_scanned_pdf(pages: tuple[str, ...], seed: str) -> bytes:
    rng = random.Random(seed)
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    width, height = A4
    for text in pages:
        canvas.drawImage(ImageReader(io.BytesIO(_scan_page(text, rng))), 0, 0, width, height)
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def stack_pdf(stack: LabeledStack) -> bytes:
    if stack.channel == Channel.SCAN:
        return render_scanned_pdf(stack.pages, stack.stack_id)
    return render_pdf_pages(stack.pages)


def _stack_json(stack: LabeledStack) -> dict[str, object]:
    return {
        "stack_id": stack.stack_id,
        "channel": stack.channel.value,
        "pages": list(stack.pages),
        "parts": [
            {
                "first_page": part.first_page,
                "last_page": part.last_page,
                "truth": ground_truth_json(part.truth),
            }
            for part in stack.parts
        ],
    }


def _stack_from_json(raw: dict[str, object]) -> LabeledStack:
    pages = raw["pages"]
    parts = raw["parts"]
    assert isinstance(pages, list)
    assert isinstance(parts, list)
    return LabeledStack(
        stack_id=str(raw["stack_id"]),
        channel=Channel(str(raw["channel"])),
        pages=tuple(str(page) for page in pages),
        parts=tuple(
            StackTruthPart(
                int(part["first_page"]),
                int(part["last_page"]),
                ground_truth_from_json(part["truth"]),
            )
            for part in parts
        ),
    )


def write_stacks(stacks: list[LabeledStack], corpus: Path, files: Path) -> None:
    corpus.parent.mkdir(parents=True, exist_ok=True)
    files.mkdir(parents=True, exist_ok=True)
    corpus.write_text(
        "".join(json.dumps(_stack_json(stack), ensure_ascii=False) + "\n" for stack in stacks),
        encoding="utf-8",
    )
    for stack in stacks:
        (files / f"{stack.stack_id}.pdf").write_bytes(stack_pdf(stack))


def load_stacks(corpus: Path) -> list[LabeledStack]:
    return [
        _stack_from_json(json.loads(line))
        for line in corpus.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
