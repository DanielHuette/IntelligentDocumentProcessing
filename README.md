# KI-Belegerfassung

**Automatic AI document capture and invoice checking**

[Deutsche Fassung](README.de.md) · [Live demo](https://daniel-huette.repocity.io/belegerfassung/)

![tests](https://img.shields.io/endpoint?url=https%3A%2F%2Fdaniel-huette.repocity.io%2Fbelegerfassung%2Fstatus.json)

Turns a scanned pile of paper into filed records. The stack arrives as one PDF; the system splits it into documents, recognises invoices, delivery notes, contracts, reminders and more, files each one with the right customer through an n8n workflow and books an invoice only when totals, tax rate and mandatory fields are right. Everything else goes to a person with the reason attached. Try the 100-page sample stack or your own PDF at **https://daniel-huette.repocity.io/belegerfassung/**.

![Demo: a scanned stack is split, sorted and filed by customer](docs/demo.gif)

**Measured on 12 stacks with 302 pages and 240 documents:** Claude Sonnet 5.5, used in production, split **every** stack correctly, handled **232 of 240** documents exactly right (filed, booked or sent to review), filed or booked **0** documents wrongly and costs **$0.64 per 100 pages**. Every miss is a needless review, never a wrong booking. Claude Haiku first with Sonnet for unsure stacks would cost $0.40 but booked a faulty invoice, so stacks go to Sonnet alone. Single invoices: **0 faulty invoices booked** on 100 documents at $1.31 per 1,000.

## How a stack is processed

```mermaid
flowchart LR
    A[Stack as one PDF, up to 30 pages] --> B[n8n: count pages, check limits]
    B --> C[Claude Sonnet 5.5: page ranges, type, customer, amounts]
    C --> D{Rules in code}
    D -- every page once, all sure, all checks pass --> F[(PostgreSQL: filed with the customer / invoice booked)]
    D -- anything else --> G[(Review queue with reasons)]
```

Every page has to belong to exactly one document, otherwise the whole stack goes to review ("page split unclear"). Invoices pass the same checks as single invoices below; scams, unknown senders and documents with a confidence below 0.85 are never filed automatically. The customer register on the demo page shows what the workflow filed for each customer in the visitor's session.

### Stack results

12 synthetic stacks (seed 8181), half scanned at low quality, half as text PDFs, with multi-page invoices and contracts, continuation pages, duplicates, faulty invoices and scams. "Handled right" means: page range right, and exactly the right thing done with it.

| System | Handled right | Split right | Type right | Customer right | Filed or booked wrongly | Needless reviews | Cost per 100 pages | Median time per stack |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Claude Sonnet 5.5** | 96.7 % | 100.0 % | 99.6 % | 99.2 % | 0 | 8 | $0.64 | 34.0 s |
| Claude Haiku 5.5, unsure stacks to Claude Sonnet 5.5 | 99.2 % | 100.0 % | 99.6 % | 100.0 % | 1 | 1 | $0.40 | 49.0 s |
| Claude Haiku 5.5 | 87.5 % | 99.2 % | 98.3 % | 98.3 % | 3 | 26 | $0.03 | 21.4 s |

The staged setup books a two-page invoice without VAT ID because Haiku is sure about it, so Sonnet is never asked. Sonnet's eight needless reviews are invoices it judged incomplete, the safe side. The earlier run with the previous prompt (commit 8ff3fbb) gave the same picture: Sonnet 98.8 % and 0 wrong, staged 97.9 % and 2 faulty bookings. Cost of this run: $2.03. Raw answers: [results/stapel/raw](results/stapel/raw).

## How a single invoice is decided

```mermaid
flowchart LR
    A[Upload: PDF, photo or text] --> B[n8n: read PDF text, or pass the image]
    B --> C[Claude Haiku 5.5: type, supplier, completeness, amounts]
    C --> D{Rules}
    D -- only uncertainty --> E[Claude Sonnet 5.5 decides again]
    E --> D2{Rules}
    D -- all sure, all checks pass --> F[(PostgreSQL: booked)]
    D2 -- all sure, all checks pass --> F
    D -- hard failure --> G[(PostgreSQL: review queue with reasons)]
    D2 -- anything else --> G
```

| Check | Done by | Rule |
|---|---|---|
| Document is an invoice | model | type `invoice`, confidence ≥ 0.85 |
| Supplier is in master data | model | one of 15 suppliers, confidence ≥ 0.85 |
| Mandatory fields of a German invoice | model | probability ≥ 0.85 |
| Invoice number printed | model | not empty |
| Totals add up | code | net + tax = gross (±0.01), tax = rate × net (±0.02) |
| German tax rate | code | 19 % or 7 % |
| Not booked before | database trigger | supplier + invoice number unique per visitor |

Claude Sonnet is asked only when every reason for review is uncertainty (a confidence below 0.85). A wrong total, an unknown supplier, a missing invoice number or a document that is no invoice goes to review without a second model.

The thresholds, prompts and rules live once in the Python package. `belegerfassung workflow` writes the n8n workflows from it, and a test runs the JavaScript rules inside n8n against the Python rules on the same cases.

## Single invoice results

100 synthetic documents (seed 2027), 48 as text, 28 as PDF, 24 as photographed scan. The right answer is known for every document because the generator plants every fault on purpose: wrong totals, missing VAT ID, foreign tax rate, missing invoice number, unknown supplier, duplicates, plus credit notes, reminders, delivery notes, contracts, receipts, bank statements, e-mails and scams.

### Best combinations

"unsure cases to X" means X decides again only when every reason for review is uncertainty. "must both approve" books only when both models would book. Combinations are computed from the stored answers of the single models.

| System | Routed correctly | Faulty invoices booked | Needless reviews | Gross amount right | Median latency | Cost per 1,000 docs | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude Haiku 5.5, unsure cases to DeepSeek V4.1 Flash | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.58 | 0 |
| Claude Haiku 5.5, unsure cases to Qwen 3.8 Flash | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.59 | 0 |
| Claude Haiku 5.5, unsure cases to MiniMax M4 | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.66 | 0 |
| Claude Haiku 5.5, unsure cases to Gemini 3.8 Flash | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.72 | 0 |
| Qwen 3.8 Flash, unsure cases to Claude Haiku 5.5 | 100.0 % | 0 | 0 | 100.0 % | 13.8 s | $0.74 | 0 |
| Qwen 3.8 Flash, unsure cases to DeepSeek V4.1 Flash | 100.0 % | 0 | 0 | 100.0 % | 13.8 s | $0.74 | 0 |
| Qwen 3.8 Flash, unsure cases to MiniMax M4 | 100.0 % | 0 | 0 | 100.0 % | 13.8 s | $0.77 | 0 |
| Claude Haiku 5.5, unsure cases to GPT-5.6 Terra | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.79 | 0 |
| Qwen 3.8 Flash, unsure cases to Gemini 3.8 Flash | 100.0 % | 0 | 0 | 100.0 % | 13.8 s | $0.80 | 0 |
| Claude Haiku 5.5, unsure cases to Qwen 4 Max | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $0.81 | 0 |
| **Claude Haiku 5.5, unsure cases to Claude Sonnet 5.5** | 100.0 % | 0 | 0 | 100.0 % | 2.6 s | $1.31 | 0 |

### Single models

| System | Routed correctly | Faulty invoices booked | Needless reviews | Gross amount right | Median latency | Cost per 1,000 docs | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| Qwen 3.8 Flash | 100.0 % | 0 | 0 | 100.0 % | 13.8 s | $0.72 | 0 |
| DeepSeek V4.1 Flash | 100.0 % | 0 | 0 | 100.0 % | 4.9 s | $0.84 | 0 |
| MiniMax M4 | 100.0 % | 0 | 0 | 100.0 % | 5.2 s | $1.72 | 0 |
| Gemini 3.8 Flash | 100.0 % | 0 | 0 | 100.0 % | 2.8 s | $2.44 | 0 |
| Qwen 4 Max | 100.0 % | 0 | 0 | 100.0 % | 7.9 s | $3.48 | 0 |
| GPT-5.6 Terra | 100.0 % | 0 | 0 | 100.0 % | 2.1 s | $3.79 | 0 |
| Kimi K3.1 Pro | 100.0 % | 0 | 0 | 100.0 % | 7.5 s | $6.66 | 0 |
| Grok 4.7 | 100.0 % | 0 | 0 | 100.0 % | 6.5 s | $7.34 | 0 |
| Gemini 4 Hydrogen | 100.0 % | 0 | 0 | 100.0 % | 5.5 s | $8.75 | 0 |
| Claude Sonnet 5.5 | 100.0 % | 0 | 0 | 100.0 % | 3.9 s | $10.79 | 0 |
| Claude Haiku 5.5 | 96.0 % | 0 | 4 | 100.0 % | 2.6 s | $0.54 | 0 |
| GPT-5.6 Luna | 99.0 % | 1 | 0 | 100.0 % | 2.7 s | $0.44 | 0 |
| Gemma 4 31B | 99.0 % | 1 | 0 | 97.6 % | 6.0 s | $0.49 | 0 |
| GLM 5.4 | 99.0 % | 1 | 0 | 100.0 % | 1.4 s | $2.65 | 0 |
| Mistral Small 2603 | 97.0 % | 3 | 0 | 100.0 % | 3.8 s | $0.47 | 0 |
| Llama 4 Maverick | 97.0 % | 3 | 0 | 97.6 % | 2.8 s | $0.61 | 0 |

All models got the same instruction. Claude runs through the Anthropic API, every other model through OpenRouter; costs are what was billed. Prices checked on 2026-12-11. Total cost of this measurement: $5.18.

Limitations: the documents are synthetic, one run per model, latency depends on provider load at that hour. 10 of 16 single models route every document correctly, so this set separates cost, speed and the weaker models, not the strongest ones. Production uses Claude only; on this set a cheaper mix with another provider reaches the same result (Claude Haiku 5.5, unsure cases to DeepSeek V4.1 Flash, $0.58 per 1,000 documents).

## Quality gate on every change

A fixed set of 50 documents ([data/quality.jsonl](data/quality.jsonl)) runs through the production setup whenever prompts, rules, parsing or the model choice change. A new version replaces the live demo only if no faulty invoice would be booked and at most one document is routed worse than the stored baseline ([results/quality_baseline.json](results/quality_baseline.json), 50 of 50 correct).

## Operation

Everything runs on one Hostinger server:

| Part | Where |
|---|---|
| Workflows | the server's n8n, generated by `belegerfassung workflow` |
| Storage | PostgreSQL 17 in its own container ([deploy/schema.sql](deploy/schema.sql)) |
| Page and upload | nginx behind Traefik at `/belegerfassung/` |
| Public API | only `/belegerfassung/api/pruefen`, `/stapel`, `/kunden` and `/kennzahlen`, rate-limited; the n8n editor is not exposed |
| Updates | a systemd timer checks GitHub every five minutes, runs lint, type check, tests and, when decisions changed, the quality gate, then deploys ([deploy/aktualisieren.sh](deploy/aktualisieren.sh)) |

Uploaded files are discarded after reading. Results are deleted after seven days; only daily totals stay for the cost figures on the page.

## Run it yourself

```bash
uv sync
cp .env.example .env                           # ANTHROPIC_API_KEY, OPENROUTER_API_KEY
uv run belegerfassung corpus                   # data/corpus.jsonl and the PDF and scan files
uv run belegerfassung benchmark --systems haiku,sonnet --limit 10
uv run belegerfassung report                   # results/benchmark.md and results/summary.json
uv run belegerfassung stacks                   # data/stacks.jsonl and the stack PDFs
uv run belegerfassung stack-benchmark --budget 5
uv run belegerfassung stack-report             # results/stapel/summary.json
uv run belegerfassung workflow                 # n8n/*.json
uv run pytest
```

`belegerfassung benchmark` resumes where it stopped and stops before the OpenRouter key runs out (`--openrouter-reserve`). `belegerfassung quality` runs the quality gate, `belegerfassung deploy` updates the server.

## Repository layout

| Path | Content |
|---|---|
| `src/belegerfassung/` | corpus generator with PDF and scan rendering, model clients, rules, benchmark, report, quality gate, workflow builder, deployment |
| `data/` | the measured documents and the quality set |
| `results/` | raw answers per model, `summary.json`, tables; `results/stapel/` for stacks |
| `n8n/` | generated workflows |
| `web/` | demo page with stack upload, single invoice check and customer register |
| `deploy/` | database schema, containers, routes, update timer |
| `tests/` | unit tests; JavaScript rules checked against Python |

All suppliers, tax IDs and bank details are invented. Telekom and Amazon Web Services appear by name only.

## License

MIT
