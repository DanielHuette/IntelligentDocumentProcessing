from __future__ import annotations

import io
import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from belegerfassung.domain import Channel, LabeledDocument

FONT_PATH = Path(__file__).parent / "fonts" / "DejaVuSansMono.ttf"
PDF_FONT = "DejaVuSansMono"
PDF_FONT_SIZE = 8.5
PDF_MARGIN = 42
PDF_LINE_HEIGHT = 11
LINE_LIMIT = 100
SCAN_WIDTH = 1240
SCAN_MARGIN = 70
SCAN_FONT_SIZE = 17
SCAN_LINE_HEIGHT = 24
SCAN_MAX_TILT_DEGREES = 1.2
SCAN_NOISE_SHARE = 0.08
SCAN_JPEG_QUALITY = 60
SUFFIXES = {Channel.PDF: ".pdf", Channel.SCAN: ".jpg"}


@dataclass(frozen=True, slots=True)
class DocumentInput:
    text: str | None = None
    jpeg: bytes | None = None
    pdf: bytes | None = None
    page_count: int = 0


def _wrapped_lines(text: str) -> list[str]:
    return [
        line[start : start + LINE_LIMIT]
        for line in text.splitlines()
        for start in range(0, max(len(line), 1), LINE_LIMIT)
    ]


def render_pdf_pages(pages: tuple[str, ...] | list[str]) -> bytes:
    if PDF_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(PDF_FONT, str(FONT_PATH)))
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    _, height = A4
    for page_number, text in enumerate(pages):
        if page_number:
            canvas.showPage()
        y = height - PDF_MARGIN
        canvas.setFont(PDF_FONT, PDF_FONT_SIZE)
        for line in _wrapped_lines(text):
            if y < PDF_MARGIN:
                canvas.showPage()
                canvas.setFont(PDF_FONT, PDF_FONT_SIZE)
                y = height - PDF_MARGIN
            canvas.drawString(PDF_MARGIN, y, line)
            y -= PDF_LINE_HEIGHT
    canvas.save()
    return buffer.getvalue()


def render_pdf(text: str) -> bytes:
    return render_pdf_pages([text])


def render_scan(text: str, rng: random.Random) -> bytes:
    lines = _wrapped_lines(text)
    height = 2 * SCAN_MARGIN + SCAN_LINE_HEIGHT * len(lines)
    page = Image.new("L", (SCAN_WIDTH, height), 255)
    draw = ImageDraw.Draw(page)
    font = ImageFont.truetype(str(FONT_PATH), SCAN_FONT_SIZE)
    for index, line in enumerate(lines):
        draw.text((SCAN_MARGIN, SCAN_MARGIN + index * SCAN_LINE_HEIGHT), line, fill=30, font=font)
    tilted = page.rotate(
        rng.uniform(-SCAN_MAX_TILT_DEGREES, SCAN_MAX_TILT_DEGREES),
        resample=Image.Resampling.BICUBIC,
        fillcolor=235,
    )
    noise = Image.frombytes("L", tilted.size, rng.randbytes(tilted.width * tilted.height))
    grainy = Image.blend(tilted, noise, SCAN_NOISE_SHARE).filter(ImageFilter.GaussianBlur(0.6))
    buffer = io.BytesIO()
    grainy.save(buffer, format="JPEG", quality=SCAN_JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def file_path(document: LabeledDocument, directory: Path) -> Path:
    return directory / f"{document.doc_id}{SUFFIXES[document.channel]}"


def write_files(documents: list[LabeledDocument], directory: Path) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    written = 0
    for document in documents:
        if document.channel == Channel.PDF:
            data = render_pdf(document.text)
        elif document.channel == Channel.SCAN:
            data = render_scan(document.text, random.Random(document.doc_id))
        else:
            continue
        file_path(document, directory).write_bytes(data)
        written += 1
    return written


def pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages).strip()


def document_input(document: LabeledDocument, directory: Path) -> DocumentInput:
    if document.channel == Channel.TEXT:
        return DocumentInput(text=document.text)
    data = file_path(document, directory).read_bytes()
    if document.channel == Channel.PDF:
        return DocumentInput(text=pdf_text(data))
    return DocumentInput(jpeg=data)
