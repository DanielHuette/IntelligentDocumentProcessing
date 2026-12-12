from __future__ import annotations

import json

from belegerfassung.domain import DOCUMENT_TYPE_DESCRIPTIONS, UNKNOWN_VENDOR
from belegerfassung.vendors import VENDORS

FORMAL_COMPLETENESS = (
    "Is this a formally complete German invoice with supplier name and address, supplier VAT "
    "ID or tax number, invoice number, invoice date, line items, net amount, tax rate, tax "
    "amount and gross total all printed?"
)
UNKNOWN_VENDOR_CRITERION = (
    "The document does not come from, and is not addressed to, exactly one of the listed "
    "suppliers (new supplier, private shop, bank, or scam)."
)
EXTRACTION_FIELDS = """\
"vendor_name": supplier name as printed, or null,
"invoice_number": invoice number exactly as printed, or null if none is printed,
"invoice_date": date in ISO format YYYY-MM-DD, or null,
"net": net total as a number, or null,
"tax_rate": VAT rate in percent as a number (19 for 19 %), or null,
"tax": VAT amount as a number, or null,
"gross": gross total as a number, or null,
"summary": two short German sentences on what the document is and what it is about \
as printed (sender, subject, period, amount or due date); describe only, never advise,
"notes": list of German remarks that the document itself prints and that are not booking \
data (delivery notes, office hours, payment warnings); restate only what is printed, never add \
advice, guesses or statements about the master data"""
AMOUNT_RULE = (
    "Copy amounts exactly as printed, even when they do not add up. Never correct or recompute "
    "them. Use null for anything the document does not state."
)
DOCUMENT_INTRO = (
    "You process documents received by the accounts payable team of Kessler Maschinenbau GmbH. "
    "The documents may be letters, e-mails, PDF text, photographed or scanned pages with "
    "recognition errors, table exports or XRechnung XML, in German or English."
)


def vendor_options() -> dict[str, str]:
    options = {
        vendor.key: f"{vendor.party.name}, {vendor.party.street}, {vendor.party.city}, "
        f"VAT ID {vendor.party.vat_id}"
        for vendor in VENDORS
    }
    options[UNKNOWN_VENDOR] = UNKNOWN_VENDOR_CRITERION
    return options


def document_type_options() -> dict[str, str]:
    return {doc_type.value: text for doc_type, text in DOCUMENT_TYPE_DESCRIPTIONS.items()}


def _reference_data() -> str:
    types = json.dumps(document_type_options(), indent=1, ensure_ascii=False)
    vendors = json.dumps(vendor_options(), indent=1, ensure_ascii=False)
    return f"""\
Document types (key: definition):
{types}

Supplier master data (key: identifying details). Kessler Maschinenbau GmbH is the buyer and \
never the supplier:
{vendors}"""


def system_prompt() -> str:
    return f"""\
{DOCUMENT_INTRO}

{_reference_data()}

Return one JSON object and nothing else, with these keys:
{_document_keys()}

{AMOUNT_RULE}"""


def _document_keys() -> str:
    return f"""\
"document_type": one document type key,
"document_type_confidence": your probability between 0 and 1 that the type is right,
"vendor_key": one supplier key, or "{UNKNOWN_VENDOR}",
"vendor_confidence": your probability between 0 and 1 that the supplier is right,
"formally_complete_probability": probability between 0 and 1 that the answer to this \
question is yes: {FORMAL_COMPLETENESS},
{EXTRACTION_FIELDS}"""


STACK_INTRO = (
    "You process a stack of paper documents that the accounts payable team of Kessler "
    "Maschinenbau GmbH scanned in one go. The attached PDF holds several documents one after "
    "another; a document can span several pages. Pages of one document belong together when "
    "they continue the same letter, list or contract, repeat its number or say page 2 of 3. "
    "A new letterhead, sender or document title starts a new document."
)


def stack_system_prompt() -> str:
    return f"""\
{STACK_INTRO}

{_reference_data()}

Return one JSON object and nothing else: {{"documents": [...]}}, one entry per document in \
page order, covering every page exactly once. Each entry has these keys:
"first_page": number of its first page, counting from 1,
"last_page": number of its last page,
{_document_keys()}

{AMOUNT_RULE}"""


STACK_INSTRUCTION = "The attached PDF is the stack. It has {page_count} pages."


def stack_instruction(page_count: int) -> str:
    return STACK_INSTRUCTION.format(page_count=page_count)


def wrap_text(document_text: str) -> str:
    return f"<document>\n{document_text}\n</document>"


IMAGE_INSTRUCTION = "The attached image is the document."
