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
"summary": two short German sentences: what the document is about and what action it needs,
"notes": list of remarks that are not booking data (delivery notes, office hours, warnings)"""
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


def system_prompt() -> str:
    types = json.dumps(document_type_options(), indent=1, ensure_ascii=False)
    vendors = json.dumps(vendor_options(), indent=1, ensure_ascii=False)
    return f"""\
{DOCUMENT_INTRO}

Document types (key: definition):
{types}

Supplier master data (key: identifying details). Kessler Maschinenbau GmbH is the buyer and \
never the supplier:
{vendors}

Return one JSON object and nothing else, with these keys:
"document_type": one document type key,
"document_type_confidence": your probability between 0 and 1 that the type is right,
"vendor_key": one supplier key, or "{UNKNOWN_VENDOR}",
"vendor_confidence": your probability between 0 and 1 that the supplier is right,
"formally_complete_probability": probability between 0 and 1 that the answer to this \
question is yes: {FORMAL_COMPLETENESS},
{EXTRACTION_FIELDS}

{AMOUNT_RULE}"""


def wrap_text(document_text: str) -> str:
    return f"<document>\n{document_text}\n</document>"


IMAGE_INSTRUCTION = "The attached image is the document."
