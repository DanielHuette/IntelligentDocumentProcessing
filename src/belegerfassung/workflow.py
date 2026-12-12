from __future__ import annotations

import json
import uuid
from typing import Any

from belegerfassung.corpus.stacks import SAMPLE_PAGES, SAMPLE_STACK_ID
from belegerfassung.domain import UNKNOWN_VENDOR, DocumentType
from belegerfassung.parsing import THOUSANDS_GROUP_DIGITS
from belegerfassung.prompts import (
    IMAGE_INSTRUCTION,
    STACK_INSTRUCTION,
    stack_system_prompt,
    system_prompt,
)
from belegerfassung.rules import (
    ALLOWED_TAX_RATES,
    CONFIDENCE_THRESHOLD,
    NEVER_FILED_TYPES,
    PAGE_SPLIT_UNCLEAR,
    SOFT_REASON_PREFIXES,
    SUM_TOLERANCE,
    TAX_TOLERANCE,
)
from belegerfassung.samples import FRESH_NUMBERS, SAMPLES
from belegerfassung.systems import (
    ANTHROPIC_PRICES,
    HAIKU,
    MAX_OUTPUT_TOKENS,
    SONNET,
    STACK_MAX_OUTPUT_TOKENS,
    SYSTEMS,
    THINKING_OFF,
)
from belegerfassung.vendors import VENDORS

CHECK_PATH = "belegerfassung-pruefen"
STACK_PATH = "belegerfassung-stapel"
CUSTOMERS_PATH = "belegerfassung-kunden"
FIGURES_PATH = "belegerfassung-kennzahlen"
CHECK_WORKFLOW_ID = "belegPruefen0001"
FIGURES_WORKFLOW_ID = "belegKennzahlen1"
PURGE_WORKFLOW_ID = "belegAufraeumen1"
STACK_WORKFLOW_ID = "belegStapel00001"
CUSTOMERS_WORKFLOW_ID = "belegKunden00001"
DATABASE_CREDENTIAL = {"id": "belegDatenbank01", "name": "Belegerfassung Datenbank"}
ANTHROPIC_CREDENTIAL = {"id": "belegAnthropic01", "name": "Belegerfassung Anthropic"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_CHARACTERS = 8000
MIN_PDF_TEXT_CHARACTERS = 40
DAILY_DOCUMENT_LIMIT = 200
MAX_STACK_BYTES = 10 * 1024 * 1024
MAX_STACK_PAGES = 30
DAILY_STACK_PAGE_LIMIT = 600
STACK_TIMEOUT_MS = 300_000
SAMPLE_URL = f"https://daniel-huette.repocity.io/belegerfassung/{SAMPLE_STACK_ID}.pdf"
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
MODEL_LABELS = {spec.model: spec.label for spec in SYSTEMS if spec.model in (HAIKU, SONNET)}
_NAMESPACE = uuid.UUID("0b8f3c1e-6d2a-4f0e-9a61-5c7e2d4b8a90")

GATE_JS = """\
const THRESHOLD = __THRESHOLD__;
const ALLOWED_RATES = __RATES__;
const SUM_TOLERANCE_CENTS = __SUM_CENTS__;
const TAX_TOLERANCE_CENTS = __TAX_CENTS__;
const THOUSANDS_GROUP_DIGITS = __THOUSANDS_GROUP_DIGITS__;
const SOFT_REASON_PREFIXES = __SOFT__;
const UNKNOWN_VENDOR = __UNKNOWN__;
const VENDOR_KEYS = __VENDOR_KEYS__;
const DOCUMENT_TYPES = __TYPES__;

function plainNumber(text) {
  let decimalMark = null;
  if (text.includes(',') && text.includes('.')) {
    decimalMark = text.lastIndexOf(',') > text.lastIndexOf('.') ? ',' : '.';
  } else if (text.includes(',') || text.includes('.')) {
    const mark = text.includes(',') ? ',' : '.';
    const groups = text.split(mark);
    const isGrouping = groups.length > 2 || groups[groups.length - 1].length === THOUSANDS_GROUP_DIGITS;
    decimalMark = isGrouping ? null : mark;
  }
  const digits = [...text].filter((char) => !((char === ',' || char === '.') && char !== decimalMark)).join('');
  return decimalMark ? digits.replace(decimalMark, '.') : digits;
}

function parseAmount(value) {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
  if (typeof value === 'number') return Number.isFinite(value) ? Math.round(value * 100) / 100 : null;
  const match = String(value).match(/-?[0-9.,]+/);
  if (!match) return null;
  const number = Number(plainNumber(match[0]));
  return Number.isFinite(number) ? Math.round(number * 100) / 100 : null;
}

function probability(value) {
  const number = Number(value);
  return Number.isFinite(number) ? Math.min(Math.max(number, 0), 1) : 0;
}

function parseJsonObject(text) {
  const start = String(text || '').indexOf('{');
  const end = String(text || '').lastIndexOf('}');
  if (start < 0 || end <= start) return null;
  try { return JSON.parse(text.slice(start, end + 1)); } catch (error) { return null; }
}

function answerText(body) {
  return body && Array.isArray(body.content)
    ? body.content.map((block) => block.text || '').join('') : '';
}

function classify(payload) {
  const type = String(payload.document_type).trim();
  const vendor = String(payload.vendor_key || UNKNOWN_VENDOR).trim();
  return {
    document_type: DOCUMENT_TYPES.includes(type) ? type : 'unrecognized',
    document_type_confidence: probability(payload.document_type_confidence),
    vendor_key: VENDOR_KEYS.includes(vendor) ? vendor : UNKNOWN_VENDOR,
    vendor_confidence: probability(payload.vendor_confidence),
    formally_complete_probability: probability(payload.formally_complete_probability),
  };
}

function readAnswer(body) {
  const payload = parseJsonObject(answerText(body));
  if (!payload || !payload.document_type) return null;
  return { classification: classify(payload), extraction: payload, usage: body.usage || {} };
}

function cents(value) {
  return Math.round(value * 100);
}

function arithmeticProblems(extraction) {
  const net = parseAmount(extraction.net);
  const rate = parseAmount(extraction.tax_rate);
  const tax = parseAmount(extraction.tax);
  const gross = parseAmount(extraction.gross);
  if (net === null || rate === null || tax === null || gross === null) {
    return ['totals incomplete: net, tax rate, tax and gross are required'];
  }
  const problems = [];
  const ratePercent = Math.round(rate > 1 ? rate : rate * 100);
  if (!ALLOWED_RATES.includes(ratePercent)) {
    problems.push(`tax rate ${ratePercent} % is not a German VAT rate`);
  }
  if (Math.abs(cents(net) + cents(tax) - cents(gross)) > SUM_TOLERANCE_CENTS) {
    problems.push(`net ${net.toFixed(2)} + tax ${tax.toFixed(2)} != gross ${gross.toFixed(2)}`);
  }
  if (Math.abs(Math.round(cents(net) * ratePercent / 100) - cents(tax)) > TAX_TOLERANCE_CENTS) {
    problems.push(`tax ${tax.toFixed(2)} does not match ${ratePercent} % of net ${net.toFixed(2)}`);
  }
  return problems;
}

function gate(classification, extraction) {
  if (classification.document_type !== 'invoice') {
    return { route: 'needs_review', reasons: [`document type is ${classification.document_type}, not invoice`] };
  }
  const reasons = [];
  if (classification.document_type_confidence < THRESHOLD) {
    reasons.push(`document type confidence ${classification.document_type_confidence.toFixed(2)}`);
  }
  if (classification.vendor_key === UNKNOWN_VENDOR) {
    reasons.push('vendor is not in master data');
  } else if (classification.vendor_confidence < THRESHOLD) {
    reasons.push(`vendor confidence ${classification.vendor_confidence.toFixed(2)}`);
  }
  if (classification.formally_complete_probability < THRESHOLD) {
    reasons.push(`mandatory invoice fields incomplete (probability ${classification.formally_complete_probability.toFixed(2)})`);
  }
  if (!extraction.invoice_number) reasons.push('invoice number missing');
  reasons.push(...arithmeticProblems(extraction));
  return reasons.length ? { route: 'needs_review', reasons } : { route: 'approved', reasons: [] };
}

function needsSecondOpinion(decision) {
  return decision.reasons.length > 0
    && decision.reasons.every((reason) => SOFT_REASON_PREFIXES.some((prefix) => reason.startsWith(prefix)));
}
"""

STACK_RULES_JS = """\
const NEVER_FILED = __NEVER_FILED__;
const PAGE_SPLIT_UNCLEAR = __PAGE_SPLIT_UNCLEAR__;

function isPageNumber(value) {
  return typeof value === 'number' && Number.isInteger(value);
}

function readStack(body) {
  const payload = parseJsonObject(answerText(body));
  const entries = payload && payload.documents;
  if (!Array.isArray(entries) || entries.length === 0) return null;
  const parts = [];
  for (const entry of entries) {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
    if (!isPageNumber(entry.first_page) || !isPageNumber(entry.last_page)) return null;
    if (!String(entry.document_type || '').trim()) return null;
    parts.push({
      first_page: entry.first_page,
      last_page: entry.last_page,
      classification: classify(entry),
      extraction: entry,
    });
  }
  return { parts, usage: body.usage || {} };
}

function coversEveryPageOnce(parts, pageCount) {
  let expectedFirst = 1;
  for (const part of parts) {
    if (part.first_page !== expectedFirst || part.last_page < part.first_page) return false;
    expectedFirst = part.last_page + 1;
  }
  return expectedFirst === pageCount + 1;
}

function duplicateKey(vendorKey, invoiceNumber) {
  if (!invoiceNumber) return null;
  return `${vendorKey}|${String(invoiceNumber).split(/\\s+/).join('').toUpperCase()}`;
}

function fileRoute(classification, extraction, booked) {
  if (classification.document_type === 'invoice') {
    const decision = gate(classification, extraction);
    const key = duplicateKey(classification.vendor_key, extraction.invoice_number);
    if (key !== null && booked.has(key)) {
      return { route: 'needs_review', reasons: [...decision.reasons, 'invoice already booked'] };
    }
    return decision;
  }
  if (NEVER_FILED.includes(classification.document_type)) {
    return { route: 'needs_review', reasons: [`document type is ${classification.document_type}`] };
  }
  const reasons = [];
  if (classification.document_type_confidence < THRESHOLD) {
    reasons.push(`document type confidence ${classification.document_type_confidence.toFixed(2)}`);
  }
  if (classification.vendor_key === UNKNOWN_VENDOR) {
    reasons.push('vendor is not in master data');
  } else if (classification.vendor_confidence < THRESHOLD) {
    reasons.push(`vendor confidence ${classification.vendor_confidence.toFixed(2)}`);
  }
  return reasons.length ? { route: 'needs_review', reasons } : { route: 'filed', reasons: [] };
}

function decideStack(parts, pageCount) {
  if (!coversEveryPageOnce(parts, pageCount)) {
    return parts.map(() => ({ route: 'needs_review', reasons: [PAGE_SPLIT_UNCLEAR] }));
  }
  const booked = new Set();
  return parts.map((part) => {
    const decision = fileRoute(part.classification, part.extraction, booked);
    const key = duplicateKey(part.classification.vendor_key, part.extraction.invoice_number);
    if (decision.route === 'approved' && key !== null) booked.add(key);
    return decision;
  });
}

function stackNeedsSecondOpinion(parts, pageCount) {
  if (!coversEveryPageOnce(parts, pageCount)) return true;
  return parts.some((part) => needsSecondOpinion(fileRoute(part.classification, part.extraction, new Set())));
}
"""

INTAKE_JS = """\
const SAMPLES = __SAMPLES__;
const FRESH_NUMBERS = __FRESH__;
const MAX_UPLOAD_BYTES = __MAX_BYTES__;
const MAX_CHARACTERS = __MAX_CHARACTERS__;
const IMAGE_TYPES = __IMAGE_TYPES__;

const body = $input.first().json.body || {};
const session = String(body.session || '').replace(/[^A-Za-z0-9-]/g, '').slice(0, 64) || 'anonymous';
const kind = String(body.kind || '');
const data = String(body.data || '');
const bytes = Math.floor(data.length * 3 / 4);
let text = '';
let problem = null;

if (kind === 'sample') {
  text = SAMPLES[body.sample] || '';
  if (FRESH_NUMBERS[body.sample]) {
    const number = FRESH_NUMBERS[body.sample];
    text = text.split(number).join(number.slice(0, -5) + String(Date.now()).slice(-5));
  }
  if (!text) problem = 'Dieses Beispiel gibt es nicht.';
} else if (kind === 'text') {
  text = String(body.text || '').trim();
  if (!text) problem = 'Bitte einen Rechnungstext einfügen.';
  else if (text.length > MAX_CHARACTERS) problem = `Der Text ist länger als ${MAX_CHARACTERS} Zeichen.`;
} else if (kind === 'pdf' || kind === 'image') {
  if (!data) problem = 'Die Datei ist leer.';
  else if (bytes > MAX_UPLOAD_BYTES) problem = 'Die Datei ist größer als 5 MB.';
  else if (kind === 'image' && !IMAGE_TYPES.includes(body.media_type)) problem = 'Bitte ein Foto als JPG, PNG, WEBP oder GIF hochladen.';
} else {
  problem = 'Bitte eine Datei hochladen, Text einfügen oder ein Beispiel wählen.';
}

const item = {
  json: {
    valid: problem === null,
    problem,
    kind,
    source: kind === 'sample' ? `sample:${body.sample}` : kind,
    session,
    text,
    data: kind === 'pdf' || kind === 'image' ? data : '',
    mediaType: kind === 'image' ? body.media_type : (kind === 'pdf' ? 'application/pdf' : 'text/plain'),
    startedAt: Date.now(),
  },
};
if (problem === null && kind === 'pdf') {
  item.binary = { datei: await this.helpers.prepareBinaryData(Buffer.from(data, 'base64'), 'upload.pdf', 'application/pdf') };
}
return [item];
"""

REQUEST_JS = """\
const SYSTEM_PROMPT = __PROMPT__;
const IMAGE_INSTRUCTION = __IMAGE_INSTRUCTION__;
const MIN_PDF_TEXT = __MIN_PDF_TEXT__;
const HAIKU = __HAIKU__;
const SONNET = __SONNET__;
const MAX_TOKENS = __MAX_TOKENS__;
const THINKING = __THINKING__;

const intake = $('Eingang prüfen').first().json;
const wrap = (text) => [{ type: 'text', text: `<document>\\n${text}\\n</document>` }];
let content;
let channel = intake.kind;
if (intake.kind === 'image') {
  content = [
    { type: 'image', source: { type: 'base64', media_type: intake.mediaType, data: intake.data } },
    { type: 'text', text: IMAGE_INSTRUCTION },
  ];
} else if (intake.kind === 'pdf') {
  const pdfText = String($input.first().json.text || '').trim();
  if (pdfText.length >= MIN_PDF_TEXT) {
    content = wrap(pdfText);
  } else {
    channel = 'pdf_scan';
    content = [{ type: 'document', source: { type: 'base64', media_type: 'application/pdf', data: intake.data } }];
  }
} else {
  content = wrap(intake.text);
}
const request = (model) => ({
  model,
  max_tokens: MAX_TOKENS,
  thinking: THINKING[model],
  system: SYSTEM_PROMPT,
  messages: [{ role: 'user', content }],
});
return [{ json: { channel, haikuRequest: request(HAIKU), sonnetRequest: request(SONNET) } }];
"""

FIRST_JS = """\
const first = readAnswer($input.first().json);
const decision = first ? gate(first.classification, first.extraction) : { route: 'needs_review', reasons: ['model did not answer'] };
return [{ json: { first, decision, escalate: Boolean(first) && needsSecondOpinion(decision) } }];
"""

RECORD_JS = """\
const PRICES = __PRICES__;
const HAIKU = __HAIKU__;
const SONNET = __SONNET__;
const MODEL_LABELS = __MODEL_LABELS__;
const VENDOR_NAMES = __VENDOR_NAMES__;

function cost(model, usage) {
  const price = PRICES[model];
  return (price.input * (usage.input_tokens || 0) + price.output * (usage.output_tokens || 0)) / 1e6;
}

const intake = $('Eingang prüfen').first().json;
const request = $('Anfrage bauen').first().json;
const firstStep = $('Haiku entscheidet').first().json;
let chosen = firstStep.first;
let decision = firstStep.decision;
const models = [HAIKU];
let inputTokens = chosen ? chosen.usage.input_tokens || 0 : 0;
let outputTokens = chosen ? chosen.usage.output_tokens || 0 : 0;
let costUsd = chosen ? cost(HAIKU, chosen.usage) : 0;
const escalated = $('Sonnet prüft nach').isExecuted;
if (escalated) {
  const second = readAnswer($('Sonnet prüft nach').first().json);
  models.push(SONNET);
  if (second) {
    chosen = second;
    decision = gate(second.classification, second.extraction);
    inputTokens += second.usage.input_tokens || 0;
    outputTokens += second.usage.output_tokens || 0;
    costUsd += cost(SONNET, second.usage);
  }
}
const extraction = chosen ? chosen.extraction : {};
const classification = chosen ? chosen.classification : { document_type: 'unrecognized', vendor_key: 'unknown' };
const isoDate = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(String(extraction.invoice_date || '')) ? extraction.invoice_date : null;

return [{
  json: {
    row: {
      session_id: intake.session,
      source: intake.source,
      channel: request.channel,
      document_type: classification.document_type,
      vendor_key: classification.vendor_key,
      vendor: VENDOR_NAMES[classification.vendor_key] || extraction.vendor_name || null,
      invoice_number: extraction.invoice_number || null,
      invoice_date: isoDate,
      total_net: parseAmount(extraction.net),
      tax_rate: parseAmount(extraction.tax_rate),
      total_tax: parseAmount(extraction.tax),
      total_gross: parseAmount(extraction.gross),
      status: decision.route,
      review_reasons: decision.reasons,
      summary: extraction.summary || null,
      notes: Array.isArray(extraction.notes) ? extraction.notes.map(String) : [],
      models: models.map((model) => MODEL_LABELS[model]),
      escalated,
      input_tokens: inputTokens,
      output_tokens: outputTokens,
      cost_usd: Math.round(costUsd * 1e6) / 1e6,
      latency_ms: Date.now() - intake.startedAt,
    },
  },
}];
"""

GERMAN_JS = """\
const LABELS = {
  'totals incomplete: net, tax rate, tax and gross are required': 'Summen unvollständig: Netto, Steuersatz, Steuer und Brutto werden gebraucht',
  ' + tax ': ' + Steuer ',
  ' != gross ': ' ergibt nicht Brutto ',
  'tax rate ': 'Steuersatz ',
  'does not match': 'passt nicht zu',
  ' of net ': ' von Netto ',
  'net ': 'Netto ',
  'tax ': 'Steuer ',
  'document type is': 'Dokumentart ist',
  'not invoice': 'keine Rechnung',
  'vendor is not in master data': 'Absender steht nicht in den Stammdaten',
  'document type confidence': 'Sicherheit bei der Dokumentart',
  'vendor confidence': 'Sicherheit beim Absender',
  'mandatory invoice fields incomplete': 'Pflichtangaben der Rechnung unvollständig',
  'invoice number missing': 'Rechnungsnummer fehlt',
  'is not a German VAT rate': 'ist kein deutscher Umsatzsteuersatz',
  'invoice already booked': 'Rechnung ist bereits gebucht',
  'model did not answer': 'Das Modell hat nicht geantwortet',
  'page split unclear': 'Seitentrennung unklar',
  'confidence': 'Sicherheit',
  'probability': 'Wahrscheinlichkeit',
};
const DOCUMENT_TYPES_DE = {
  invoice: 'Rechnung', credit_note: 'Gutschrift', payment_reminder: 'Mahnung',
  delivery_note: 'Lieferschein', quote: 'Angebot', purchase_order: 'Bestellung',
  order_confirmation: 'Auftragsbestätigung', contract: 'Vertrag', termination: 'Kündigung',
  receipt: 'Quittung', bank_statement: 'Kontoauszug', email: 'E-Mail ohne Beleg',
  fraudulent_invoice: 'Verdacht auf Scheinrechnung', unrecognized: 'nicht erkannt',
};
const STATUS_DE = { approved: 'gebucht', filed: 'abgelegt', needs_review: 'zur Prüfung' };
function german(reason) {
  const typed = Object.entries(DOCUMENT_TYPES_DE).reduce((text, [key, label]) => {
    const inList = text.split(`is ${key},`).join(`is ${label},`);
    return inList.endsWith(`is ${key}`) ? inList.slice(0, -key.length) + label : inList;
  }, reason);
  return Object.entries(LABELS).reduce((text, [en, de]) => text.split(en).join(de), typed);
}
"""

RESPONSE_JS = """\
const built = $('Datensatz bauen').first().json.row;
const stored = $input.first().json;
const saved = Boolean(stored && stored.id);
const decided = saved ? stored : built;
return [{
  json: {
    saved,
    status: decided.status,
    reasons: (decided.review_reasons || []).map(german),
    document_type: DOCUMENT_TYPES_DE[built.document_type] || built.document_type,
    vendor: built.vendor,
    invoice_number: built.invoice_number,
    invoice_date: built.invoice_date,
    total_net: built.total_net,
    tax_rate: built.tax_rate,
    total_tax: built.total_tax,
    total_gross: built.total_gross,
    summary: built.summary,
    notes: built.notes,
    models: built.models,
    escalated: built.escalated,
    cost_usd: built.cost_usd,
    latency_ms: built.latency_ms,
  },
}];
"""


STACK_INTAKE_JS = """\
const MAX_STACK_BYTES = __MAX_STACK_BYTES__;
const MAX_STACK_PAGES = __MAX_STACK_PAGES__;
const SAMPLES = __SAMPLES__;

const body = $input.first().json.body || {};
const session = String(body.session || '').replace(/[^A-Za-z0-9-]/g, '').slice(0, 64) || 'anonymous';
const kind = String(body.kind || '');
let problem = null;
let pages = 0;
let data = '';
if (kind === 'sample') {
  if (!SAMPLES[body.sample]) problem = 'Diesen Beispielstapel gibt es nicht.';
  else pages = SAMPLES[body.sample].pages;
} else if (kind === 'pdf') {
  data = String(body.data || '');
  const bytes = Buffer.from(data, 'base64');
  pages = (bytes.toString('latin1').match(/\\/Type\\s*\\/Page(?![A-Za-z])/g) || []).length;
  if (!data) problem = 'Die Datei ist leer.';
  else if (bytes.length > MAX_STACK_BYTES) problem = `Die Datei ist größer als ${MAX_STACK_BYTES / 1024 / 1024} MB.`;
  else if (bytes.subarray(0, 5).toString('latin1') !== '%PDF-') problem = 'Bitte den Stapel als PDF hochladen.';
  else if (pages === 0) problem = 'Die Seiten des PDF ließen sich nicht zählen. Bitte das PDF neu speichern.';
  else if (pages > MAX_STACK_PAGES) problem = `Der Stapel hat ${pages} Seiten, erlaubt sind ${MAX_STACK_PAGES}.`;
} else {
  problem = 'Bitte ein PDF hochladen oder den Beispielstapel wählen.';
}
return [{
  json: {
    valid: problem === null,
    problem,
    kind,
    sample: kind === 'sample' ? body.sample : null,
    source: kind === 'sample' ? `sample:${body.sample}` : 'stack',
    session,
    pages,
    data,
    startedAt: Date.now(),
  },
}];
"""

SAMPLE_PDF_JS = """\
const buffer = await this.helpers.getBinaryDataBuffer(0, 'data');
return [{ json: { data: buffer.toString('base64') } }];
"""

STACK_REQUEST_JS = """\
const SYSTEM_PROMPT = __PROMPT__;
const INSTRUCTION = __INSTRUCTION__;
const HAIKU = __HAIKU__;
const SONNET = __SONNET__;
const MAX_TOKENS = __MAX_TOKENS__;
const THINKING = __THINKING__;

const intake = $('Eingang prüfen').first().json;
const data = $('Beispiel vorbereiten').isExecuted ? $('Beispiel vorbereiten').first().json.data : intake.data;
const content = [
  { type: 'document', source: { type: 'base64', media_type: 'application/pdf', data } },
  { type: 'text', text: INSTRUCTION.replace('{page_count}', String(intake.pages)) },
];
const request = (model) => ({
  model,
  max_tokens: MAX_TOKENS,
  thinking: THINKING[model],
  system: SYSTEM_PROMPT,
  messages: [{ role: 'user', content }],
});
return [{ json: { pageCount: intake.pages, haikuRequest: request(HAIKU), sonnetRequest: request(SONNET) } }];
"""

STACK_FIRST_JS = """\
const first = readStack($input.first().json);
const pageCount = $('Anfrage bauen').first().json.pageCount;
return [{ json: { first, escalate: first === null || stackNeedsSecondOpinion(first.parts, pageCount) } }];
"""

STACK_RECORD_JS = """\
const PRICES = __PRICES__;
const HAIKU = __HAIKU__;
const SONNET = __SONNET__;
const MODEL_LABELS = __MODEL_LABELS__;
const VENDOR_NAMES = __VENDOR_NAMES__;

function cost(model, usage) {
  const price = PRICES[model];
  return (price.input * (usage.input_tokens || 0) + price.output * (usage.output_tokens || 0)) / 1e6;
}

const intake = $('Eingang prüfen').first().json;
const pageCount = $('Anfrage bauen').first().json.pageCount;
const firstBody = $('Haiku liest').first().json;
let chosen = $('Haiku entscheidet').first().json.first;
const models = [HAIKU];
let inputTokens = (firstBody.usage || {}).input_tokens || 0;
let outputTokens = (firstBody.usage || {}).output_tokens || 0;
let costUsd = cost(HAIKU, firstBody.usage || {});
const escalated = $('Sonnet liest nach').isExecuted;
if (escalated) {
  const secondBody = $('Sonnet liest nach').first().json;
  const second = readStack(secondBody);
  models.push(SONNET);
  inputTokens += (secondBody.usage || {}).input_tokens || 0;
  outputTokens += (secondBody.usage || {}).output_tokens || 0;
  costUsd += cost(SONNET, secondBody.usage || {});
  if (second) chosen = second;
}
const parts = chosen ? chosen.parts : [];
const decisions = decideStack(parts, pageCount);
const isoDate = (value) => (/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(String(value || '')) ? value : null);
const documents = parts.map((part, index) => ({
  channel: 'stack',
  document_type: part.classification.document_type,
  vendor_key: part.classification.vendor_key,
  vendor: VENDOR_NAMES[part.classification.vendor_key] || part.extraction.vendor_name || null,
  invoice_number: part.extraction.invoice_number || null,
  invoice_date: isoDate(part.extraction.invoice_date),
  total_net: parseAmount(part.extraction.net),
  tax_rate: parseAmount(part.extraction.tax_rate),
  total_tax: parseAmount(part.extraction.tax),
  total_gross: parseAmount(part.extraction.gross),
  status: decisions[index].route,
  review_reasons: decisions[index].reasons,
  summary: part.extraction.summary || null,
  notes: Array.isArray(part.extraction.notes) ? part.extraction.notes.map(String) : [],
  first_page: part.first_page,
  last_page: part.last_page,
}));
return [{
  json: {
    stack: {
      session_id: intake.session,
      source: intake.source,
      pages: pageCount,
      models: models.map((model) => MODEL_LABELS[model]),
      escalated,
      input_tokens: inputTokens,
      output_tokens: outputTokens,
      cost_usd: Math.round(costUsd * 1e6) / 1e6,
      latency_ms: Date.now() - intake.startedAt,
      documents,
    },
  },
}];
"""

STACK_RESPONSE_JS = """\
const stack = $('Datensätze bauen').first().json.stack;
const stored = ($input.first().json.stored || {});
const statusByPage = Object.fromEntries((stored.documents || []).map((entry) => [entry.first_page, entry]));
const documents = stack.documents.map((document) => {
  const saved = statusByPage[document.first_page] || document;
  return {
    pages: document.first_page === document.last_page ? `${document.first_page}` : `${document.first_page}–${document.last_page}`,
    page_count: document.last_page - document.first_page + 1,
    document_type: DOCUMENT_TYPES_DE[document.document_type] || document.document_type,
    customer: document.vendor_key === 'unknown' ? null : document.vendor,
    invoice_number: document.invoice_number,
    total_gross: document.total_gross,
    status: saved.status,
    status_label: STATUS_DE[saved.status],
    reasons: (saved.review_reasons || []).map(german),
    summary: document.summary,
  };
});
const types = {};
for (const document of documents) types[document.document_type] = (types[document.document_type] || 0) + 1;
const automatic = documents.filter((document) => document.status !== 'needs_review');
return [{
  json: {
    saved: Boolean(stored.stack_id),
    stack_id: stored.stack_id || null,
    pages: stack.pages,
    documents_count: documents.length,
    automatic: automatic.length,
    needs_review: documents.length - automatic.length,
    customers: new Set(automatic.filter((document) => document.customer).map((document) => document.customer)).size,
    types: Object.entries(types).sort((a, b) => b[1] - a[1]).map(([label, count]) => ({ label, count })),
    documents,
    models: stack.models,
    escalated: stack.escalated,
    cost_usd: stack.cost_usd,
    latency_ms: stack.latency_ms,
    from_memory: false,
  },
}];
"""

CUSTOMERS_JS = """\
const query = $input.first().json.query || {};
const session = String(query.session || '').replace(/[^A-Za-z0-9-]/g, '').slice(0, 64) || 'anonymous';
return [{ json: { session } }];
"""


def _fill(template: str, values: dict[str, Any]) -> str:
    code = template
    for marker, value in values.items():
        code = code.replace(f"__{marker}__", json.dumps(value, ensure_ascii=False))
    return code


def _node_id(name: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, name))


def _node(
    name: str,
    node_type: str,
    version: float,
    position: tuple[int, int],
    parameters: dict[str, Any],
    **settings: Any,
) -> dict[str, Any]:
    return {
        "parameters": parameters,
        "id": _node_id(name),
        "name": name,
        "type": node_type,
        "typeVersion": version,
        "position": list(position),
        **settings,
    }


def _code(name: str, position: tuple[int, int], js: str) -> dict[str, Any]:
    return _node(name, "n8n-nodes-base.code", 2, position, {"jsCode": js})


def _if(name: str, position: tuple[int, int], left: str) -> dict[str, Any]:
    return _node(
        name,
        "n8n-nodes-base.if",
        2.2,
        position,
        {
            "conditions": {
                "options": {
                    "caseSensitive": True,
                    "leftValue": "",
                    "typeValidation": "strict",
                    "version": 2,
                },
                "conditions": [
                    {
                        "id": _node_id(name + "-condition"),
                        "leftValue": left,
                        "rightValue": "",
                        "operator": {"type": "boolean", "operation": "true", "singleValue": True},
                    }
                ],
                "combinator": "and",
            },
            "options": {},
        },
    )


def _anthropic(
    name: str, position: tuple[int, int], request_field: str, timeout_ms: int = 60_000
) -> dict[str, Any]:
    return _node(
        name,
        "n8n-nodes-base.httpRequest",
        4.2,
        position,
        {
            "method": "POST",
            "url": "https://api.anthropic.com/v1/messages",
            "authentication": "genericCredentialType",
            "genericAuthType": "httpHeaderAuth",
            "sendHeaders": True,
            "headerParameters": {
                "parameters": [{"name": "anthropic-version", "value": "2023-06-01"}]
            },
            "sendBody": True,
            "specifyBody": "json",
            "jsonBody": f"={{{{ JSON.stringify($('Anfrage bauen').first().json.{request_field}) }}}}",
            "options": {"timeout": timeout_ms},
        },
        credentials={"httpHeaderAuth": ANTHROPIC_CREDENTIAL},
        retryOnFail=True,
        maxTries=3,
        waitBetweenTries=2000,
        onError="continueRegularOutput",
    )


def _postgres(
    name: str, position: tuple[int, int], query: str, parameters: str | None = None
) -> dict[str, Any]:
    options: dict[str, Any] = {}
    if parameters is not None:
        options["queryReplacement"] = parameters
    return _node(
        name,
        "n8n-nodes-base.postgres",
        2.6,
        position,
        {"operation": "executeQuery", "query": query, "options": options},
        credentials={"postgres": DATABASE_CREDENTIAL},
        alwaysOutputData=True,
        onError="continueRegularOutput",
    )


def _respond(name: str, position: tuple[int, int], body: str, status: int) -> dict[str, Any]:
    return _node(
        name,
        "n8n-nodes-base.respondToWebhook",
        1.4,
        position,
        {
            "respondWith": "json",
            "responseBody": body,
            "options": {"responseCode": status},
        },
    )


def _webhook(name: str, path: str, method: str) -> dict[str, Any]:
    return _node(
        name,
        "n8n-nodes-base.webhook",
        2.1,
        (0, 300),
        {"httpMethod": method, "path": path, "responseMode": "responseNode", "options": {}},
        webhookId=_node_id(path),
    )


def _connect(*pairs: tuple[str, str, int]) -> dict[str, Any]:
    connections: dict[str, Any] = {}
    for source, target, output in pairs:
        outputs = connections.setdefault(source, {"main": []})["main"]
        while len(outputs) <= output:
            outputs.append([])
        outputs[output].append({"node": target, "type": "main", "index": 0})
    return connections


def gate_js() -> str:
    return _fill(
        GATE_JS,
        {
            "THRESHOLD": CONFIDENCE_THRESHOLD,
            "RATES": sorted(int(rate * 100) for rate in ALLOWED_TAX_RATES),
            "SUM_CENTS": int(SUM_TOLERANCE * 100),
            "TAX_CENTS": int(TAX_TOLERANCE * 100),
            "THOUSANDS_GROUP_DIGITS": THOUSANDS_GROUP_DIGITS,
            "SOFT": list(SOFT_REASON_PREFIXES),
            "UNKNOWN": UNKNOWN_VENDOR,
            "VENDOR_KEYS": [vendor.key for vendor in VENDORS],
            "TYPES": [document_type.value for document_type in DocumentType],
        },
    )


def intake_js() -> str:
    return _fill(
        INTAKE_JS,
        {
            "SAMPLES": SAMPLES,
            "FRESH": FRESH_NUMBERS,
            "MAX_BYTES": MAX_UPLOAD_BYTES,
            "MAX_CHARACTERS": MAX_CHARACTERS,
            "IMAGE_TYPES": list(IMAGE_TYPES),
        },
    )


def request_js() -> str:
    return _fill(
        REQUEST_JS,
        {
            "PROMPT": system_prompt(),
            "IMAGE_INSTRUCTION": IMAGE_INSTRUCTION,
            "MIN_PDF_TEXT": MIN_PDF_TEXT_CHARACTERS,
            "HAIKU": HAIKU,
            "SONNET": SONNET,
            "MAX_TOKENS": MAX_OUTPUT_TOKENS,
            "THINKING": THINKING_OFF,
        },
    )


def _prices() -> dict[str, dict[str, float]]:
    return {
        model: {"input": float(price.input), "output": float(price.output)}
        for model, price in ANTHROPIC_PRICES.items()
    }


def record_js() -> str:
    prices = _prices()
    return (
        gate_js()
        + "\n"
        + _fill(
            RECORD_JS,
            {
                "PRICES": prices,
                "HAIKU": HAIKU,
                "SONNET": SONNET,
                "MODEL_LABELS": MODEL_LABELS,
                "VENDOR_NAMES": {vendor.key: vendor.party.name for vendor in VENDORS},
            },
        )
    )


def stack_rules_js() -> str:
    return (
        gate_js()
        + "\n"
        + _fill(
            STACK_RULES_JS,
            {"NEVER_FILED": sorted(NEVER_FILED_TYPES), "PAGE_SPLIT_UNCLEAR": PAGE_SPLIT_UNCLEAR},
        )
    )


def response_js() -> str:
    return GERMAN_JS + "\n" + RESPONSE_JS


def stack_intake_js() -> str:
    return _fill(
        STACK_INTAKE_JS,
        {
            "MAX_STACK_BYTES": MAX_STACK_BYTES,
            "MAX_STACK_PAGES": MAX_STACK_PAGES,
            "SAMPLES": {SAMPLE_STACK_ID: {"pages": SAMPLE_PAGES}},
        },
    )


def stack_request_js() -> str:
    return _fill(
        STACK_REQUEST_JS,
        {
            "PROMPT": stack_system_prompt(),
            "INSTRUCTION": STACK_INSTRUCTION,
            "HAIKU": HAIKU,
            "SONNET": SONNET,
            "MAX_TOKENS": STACK_MAX_OUTPUT_TOKENS,
            "THINKING": THINKING_OFF,
        },
    )


def stack_record_js() -> str:
    return (
        stack_rules_js()
        + "\n"
        + _fill(
            STACK_RECORD_JS,
            {
                "PRICES": _prices(),
                "HAIKU": HAIKU,
                "SONNET": SONNET,
                "MODEL_LABELS": MODEL_LABELS,
                "VENDOR_NAMES": {vendor.key: vendor.party.name for vendor in VENDORS},
            },
        )
    )


def stack_response_js() -> str:
    return GERMAN_JS + "\n" + STACK_RESPONSE_JS


def stack_workflow() -> dict[str, Any]:
    intake = "$('Eingang prüfen').first().json"
    nodes = [
        _webhook("Stapel empfangen", STACK_PATH, "POST"),
        _code("Eingang prüfen", (220, 300), stack_intake_js()),
        _if("Gültig?", (440, 300), "={{ $json.valid }}"),
        _respond(
            "Hinweis senden",
            (660, 520),
            f"={{{{ JSON.stringify({{ problem: {intake}.problem }}) }}}}",
            400,
        ),
        _if("Beispielstapel?", (660, 300), f"={{{{ {intake}.kind === 'sample' }}}}"),
        _postgres(
            "Beispiel aus Speicher",
            (880, 140),
            "select belegerfassung.sample_for_session($1, $2) as answer",
            f"={{{{ [{intake}.sample, {intake}.session] }}}}",
        ),
        _if(
            "Im Speicher?",
            (1100, 140),
            "={{ $json.answer !== null && $json.answer !== undefined }}",
        ),
        _respond(
            "Gespeichertes Beispiel senden", (1320, 40), "={{ JSON.stringify($json.answer) }}", 200
        ),
        _node(
            "Beispielstapel laden",
            "n8n-nodes-base.httpRequest",
            4.2,
            (1320, 220),
            {
                "method": "GET",
                "url": SAMPLE_URL,
                "options": {"response": {"response": {"responseFormat": "file"}}},
            },
        ),
        _code("Beispiel vorbereiten", (1540, 220), SAMPLE_PDF_JS),
        _postgres("Seiten heute lesen", (880, 420), "select belegerfassung.pages_today() as pages"),
        _if(
            "Unter Seitenlimit?",
            (1100, 420),
            f"={{{{ Number($json.pages) + {intake}.pages <= {DAILY_STACK_PAGE_LIMIT} }}}}",
        ),
        _respond(
            "Limit melden",
            (1320, 620),
            '={{ JSON.stringify({ problem: "Für heute sind genug Seiten gelesen. Bitte morgen wieder." }) }}',
            429,
        ),
        _code("Anfrage bauen", (1760, 300), stack_request_js()),
        _anthropic("Haiku liest", (1980, 300), "haikuRequest", STACK_TIMEOUT_MS),
        _code("Haiku entscheidet", (2200, 300), stack_rules_js() + "\n" + STACK_FIRST_JS),
        _if("Unsicher?", (2420, 300), "={{ $json.escalate }}"),
        _anthropic("Sonnet liest nach", (2640, 200), "sonnetRequest", STACK_TIMEOUT_MS),
        _code("Datensätze bauen", (2860, 300), stack_record_js()),
        _postgres(
            "Speichern",
            (3080, 300),
            "select belegerfassung.store_stack($1::jsonb) as stored",
            "={{ [JSON.stringify($json.stack)] }}",
        ),
        _code("Antwort aufbereiten", (3300, 300), stack_response_js()),
        _if(
            "Beispiel merken?", (3520, 300), f"={{{{ {intake}.kind === 'sample' && $json.saved }}}}"
        ),
        _postgres(
            "Beispiel merken",
            (3740, 200),
            "select belegerfassung.remember_sample($1, $2::uuid, $3::jsonb)",
            f"={{{{ [{intake}.sample, $json.stack_id, JSON.stringify($json)] }}}}",
        ),
        _respond(
            "Ergebnis senden",
            (3960, 300),
            "={{ JSON.stringify($('Antwort aufbereiten').first().json) }}",
            200,
        ),
    ]
    connections = _connect(
        ("Stapel empfangen", "Eingang prüfen", 0),
        ("Eingang prüfen", "Gültig?", 0),
        ("Gültig?", "Beispielstapel?", 0),
        ("Gültig?", "Hinweis senden", 1),
        ("Beispielstapel?", "Beispiel aus Speicher", 0),
        ("Beispielstapel?", "Seiten heute lesen", 1),
        ("Beispiel aus Speicher", "Im Speicher?", 0),
        ("Im Speicher?", "Gespeichertes Beispiel senden", 0),
        ("Im Speicher?", "Beispielstapel laden", 1),
        ("Beispielstapel laden", "Beispiel vorbereiten", 0),
        ("Beispiel vorbereiten", "Anfrage bauen", 0),
        ("Seiten heute lesen", "Unter Seitenlimit?", 0),
        ("Unter Seitenlimit?", "Anfrage bauen", 0),
        ("Unter Seitenlimit?", "Limit melden", 1),
        ("Anfrage bauen", "Haiku liest", 0),
        ("Haiku liest", "Haiku entscheidet", 0),
        ("Haiku entscheidet", "Unsicher?", 0),
        ("Unsicher?", "Sonnet liest nach", 0),
        ("Unsicher?", "Datensätze bauen", 1),
        ("Sonnet liest nach", "Datensätze bauen", 0),
        ("Datensätze bauen", "Speichern", 0),
        ("Speichern", "Antwort aufbereiten", 0),
        ("Antwort aufbereiten", "Beispiel merken?", 0),
        ("Beispiel merken?", "Beispiel merken", 0),
        ("Beispiel merken?", "Ergebnis senden", 1),
        ("Beispiel merken", "Ergebnis senden", 0),
    )
    return _workflow(STACK_WORKFLOW_ID, "Belegerfassung – Stapel einlesen", nodes, connections)


def customers_workflow() -> dict[str, Any]:
    nodes = [
        _webhook("Kunden abrufen", CUSTOMERS_PATH, "GET"),
        _code("Sitzung lesen", (220, 300), CUSTOMERS_JS),
        _postgres(
            "Kunden lesen",
            (440, 300),
            "select belegerfassung.customers_for_session($1) as customers",
            "={{ [$json.session] }}",
        ),
        _respond("Kunden senden", (660, 300), "={{ JSON.stringify($json.customers) }}", 200),
    ]
    connections = _connect(
        ("Kunden abrufen", "Sitzung lesen", 0),
        ("Sitzung lesen", "Kunden lesen", 0),
        ("Kunden lesen", "Kunden senden", 0),
    )
    return _workflow(CUSTOMERS_WORKFLOW_ID, "Belegerfassung – Kundenverwaltung", nodes, connections)


def check_workflow() -> dict[str, Any]:
    nodes = [
        _webhook("Dokument empfangen", CHECK_PATH, "POST"),
        _code("Eingang prüfen", (220, 300), intake_js()),
        _if("Gültig?", (440, 300), "={{ $json.valid }}"),
        _respond(
            "Hinweis senden",
            (660, 520),
            "={{ JSON.stringify({ problem: $('Eingang prüfen').first().json.problem }) }}",
            400,
        ),
        _postgres(
            "Tageslimit lesen", (660, 300), "select belegerfassung.documents_today() as today"
        ),
        _if(
            "Unter Tageslimit?",
            (880, 300),
            f"={{{{ Number($json.today) < {DAILY_DOCUMENT_LIMIT} }}}}",
        ),
        _respond(
            "Limit melden",
            (1100, 520),
            '={{ JSON.stringify({ problem: "Für heute sind genug Dokumente geprüft. Bitte morgen wieder." }) }}',
            429,
        ),
        _if("PDF?", (1100, 300), "={{ $('Eingang prüfen').first().json.kind === 'pdf' }}"),
        _node(
            "PDF-Text lesen",
            "n8n-nodes-base.extractFromFile",
            1,
            (1320, 200),
            {"operation": "pdf", "binaryPropertyName": "datei", "options": {}},
            alwaysOutputData=True,
            onError="continueRegularOutput",
        ),
        _code("Anfrage bauen", (1540, 300), request_js()),
        _anthropic("Haiku liest", (1760, 300), "haikuRequest"),
        _code("Haiku entscheidet", (1980, 300), gate_js() + "\n" + FIRST_JS),
        _if("Unsicher?", (2200, 300), "={{ $json.escalate }}"),
        _anthropic("Sonnet prüft nach", (2420, 200), "sonnetRequest"),
        _code("Datensatz bauen", (2640, 300), record_js()),
        _postgres(
            "Speichern",
            (2860, 300),
            "select * from belegerfassung.store_document($1::jsonb)",
            "={{ [JSON.stringify($json.row)] }}",
        ),
        _code("Antwort aufbereiten", (3080, 300), response_js()),
        _respond("Ergebnis senden", (3300, 300), "={{ JSON.stringify($json) }}", 200),
    ]
    connections = _connect(
        ("Dokument empfangen", "Eingang prüfen", 0),
        ("Eingang prüfen", "Gültig?", 0),
        ("Gültig?", "Tageslimit lesen", 0),
        ("Gültig?", "Hinweis senden", 1),
        ("Tageslimit lesen", "Unter Tageslimit?", 0),
        ("Unter Tageslimit?", "PDF?", 0),
        ("Unter Tageslimit?", "Limit melden", 1),
        ("PDF?", "PDF-Text lesen", 0),
        ("PDF?", "Anfrage bauen", 1),
        ("PDF-Text lesen", "Anfrage bauen", 0),
        ("Anfrage bauen", "Haiku liest", 0),
        ("Haiku liest", "Haiku entscheidet", 0),
        ("Haiku entscheidet", "Unsicher?", 0),
        ("Unsicher?", "Sonnet prüft nach", 0),
        ("Unsicher?", "Datensatz bauen", 1),
        ("Sonnet prüft nach", "Datensatz bauen", 0),
        ("Datensatz bauen", "Speichern", 0),
        ("Speichern", "Antwort aufbereiten", 0),
        ("Antwort aufbereiten", "Ergebnis senden", 0),
    )
    return _workflow(CHECK_WORKFLOW_ID, "Belegerfassung – Rechnung prüfen", nodes, connections)


def figures_workflow() -> dict[str, Any]:
    nodes = [
        _webhook("Kennzahlen abrufen", FIGURES_PATH, "GET"),
        _postgres("Kennzahlen lesen", (220, 300), "select belegerfassung.figures() as figures"),
        _respond("Kennzahlen senden", (440, 300), "={{ JSON.stringify($json.figures) }}", 200),
    ]
    connections = _connect(
        ("Kennzahlen abrufen", "Kennzahlen lesen", 0),
        ("Kennzahlen lesen", "Kennzahlen senden", 0),
    )
    return _workflow(FIGURES_WORKFLOW_ID, "Belegerfassung – Kennzahlen", nodes, connections)


def purge_workflow() -> dict[str, Any]:
    nodes = [
        _node(
            "Täglich",
            "n8n-nodes-base.scheduleTrigger",
            1.2,
            (0, 300),
            {"rule": {"interval": [{"field": "days", "triggerAtHour": 3}]}},
        ),
        _postgres(
            "Alte Ergebnisse löschen", (220, 300), "select belegerfassung.purge_old_documents()"
        ),
    ]
    connections = _connect(("Täglich", "Alte Ergebnisse löschen", 0))
    return _workflow(
        PURGE_WORKFLOW_ID, "Belegerfassung – Alte Ergebnisse löschen", nodes, connections
    )


def _workflow(
    workflow_id: str, name: str, nodes: list[dict[str, Any]], connections: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": workflow_id,
        "name": name,
        "nodes": nodes,
        "connections": connections,
        "settings": {"executionOrder": "v1"},
        "pinData": {},
        "active": False,
    }


def build_workflows() -> list[dict[str, Any]]:
    return [
        check_workflow(),
        stack_workflow(),
        customers_workflow(),
        figures_workflow(),
        purge_workflow(),
    ]
