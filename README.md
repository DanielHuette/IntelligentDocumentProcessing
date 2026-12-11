# Intelligent Document Processing

[Deutsche Fassung](README.de.md) · [Live demo](https://daniel-huette.repocity.io/idp/)

![tests](https://img.shields.io/endpoint?url=https%3A%2F%2Fdaniel-huette.repocity.io%2Fidp%2Fstatus.json)

An accounts-payable inbox that books an invoice only when it is sure, and sends everything else to a person with the reason attached. Upload a PDF, a photo or plain text at **https://daniel-huette.repocity.io/idp/** and see the decision, the amounts, the summary and what this one document cost.

![Demo: a photographed invoice is uploaded and booked](docs/demo.gif)

**Measured on 100 documents:** the system in production booked **0 faulty invoices**, routed **100.0 %** correctly and costs **$1.31 per 1,000 documents**, 88 % less than Claude Sonnet alone for the same result. Claude Sonnet alone: 0 faulty bookings, 100.0 % correct, $10.79. Claude Haiku alone: 0 faulty bookings, 96.0 % correct, $0.54.

## How a document is decided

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

The thresholds, prompts and rules live once in the Python package. `idp workflow` writes the n8n workflows from it, and a test runs the JavaScript rules inside n8n against the Python rules on the same cases.

## Results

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
| Workflows | the server's n8n, generated by `idp workflow` |
| Storage | PostgreSQL 17 in its own container ([deploy/schema.sql](deploy/schema.sql)) |
| Page and upload | nginx behind Traefik at `/idp/` |
| Public API | only `/idp/api/pruefen` and `/idp/api/kennzahlen`, rate-limited; the n8n editor is not exposed |
| Updates | a systemd timer checks GitHub every five minutes, runs lint, type check, tests and, when decisions changed, the quality gate, then deploys ([deploy/aktualisieren.sh](deploy/aktualisieren.sh)) |

Uploaded files are discarded after reading. Results are deleted after seven days; only daily totals stay for the cost figures on the page.

## Run it yourself

```bash
uv sync
cp .env.example .env              # ANTHROPIC_API_KEY, OPENROUTER_API_KEY
uv run idp corpus                 # data/corpus.jsonl and the PDF and scan files
uv run idp benchmark --systems haiku,sonnet --limit 10
uv run idp report                 # results/benchmark.md and results/summary.json
uv run idp workflow               # n8n/*.json
uv run pytest
```

`idp benchmark` resumes where it stopped and stops before the OpenRouter key runs out (`--openrouter-reserve`). `idp quality` runs the quality gate, `idp deploy` updates the server.

## Repository layout

| Path | Content |
|---|---|
| `src/idp/` | corpus generator with PDF and scan rendering, model clients, rules, benchmark, report, quality gate, workflow builder, deployment |
| `data/` | the measured documents and the quality set |
| `results/` | raw answers per model, `summary.json`, tables |
| `n8n/` | generated workflows |
| `web/` | project page with upload |
| `deploy/` | database schema, containers, routes, update timer |
| `tests/` | unit tests; JavaScript rules checked against Python |

All suppliers, tax IDs and bank details are invented. Telekom and Amazon Web Services appear by name only.

## License

MIT
