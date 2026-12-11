# Intelligent Document Processing

[English version](README.md) · [Live-Demo](https://daniel-huette.repocity.io/idp/)

![tests](https://img.shields.io/endpoint?url=https%3A%2F%2Fdaniel-huette.repocity.io%2Fidp%2Fstatus.json)

Ein Rechnungseingang, der nur bucht, was sicher stimmt, und alles andere mit Begründung an einen Menschen gibt. Unter **https://daniel-huette.repocity.io/idp/** lässt sich ein PDF, ein Foto oder Text hochladen; angezeigt werden Entscheidung, Beträge, Kurzfassung und was dieses eine Dokument gekostet hat.

![Demo: eine abfotografierte Rechnung wird hochgeladen und gebucht](docs/demo.gif)

**Gemessen an 100 Dokumenten:** Die Lösung im Betrieb hat **0 fehlerhafte Rechnungen gebucht**, **100,0 %** richtig entschieden und kostet **1,31 $ je 1.000 Dokumente**, 88 % weniger als Claude Sonnet allein bei gleichem Ergebnis. Claude Sonnet allein: 0 fehlerhaft gebucht, 100,0 % richtig, 10,79 $. Claude Haiku allein: 0 fehlerhaft gebucht, 96,0 % richtig, 0,54 $.

## So wird entschieden

```mermaid
flowchart LR
    A[Hochladen: PDF, Foto oder Text] --> B[n8n: PDF-Text lesen oder Bild weitergeben]
    B --> C[Claude Haiku 5.5: Art, Lieferant, Vollständigkeit, Beträge]
    C --> D{Regeln}
    D -- nur Unsicherheit --> E[Claude Sonnet 5.5 entscheidet neu]
    E --> D2{Regeln}
    D -- alles sicher, alles bestanden --> F[(PostgreSQL: gebucht)]
    D2 -- alles sicher, alles bestanden --> F
    D -- harter Fehler --> G[(PostgreSQL: Prüfwarteschlange mit Gründen)]
    D2 -- sonst --> G
```

| Prüfung | Wer | Regel |
|---|---|---|
| Dokument ist eine Rechnung | Modell | Art `invoice`, Sicherheit ≥ 0,85 |
| Lieferant steht in den Stammdaten | Modell | einer von 15 Lieferanten, Sicherheit ≥ 0,85 |
| Pflichtangaben einer deutschen Rechnung | Modell | Wahrscheinlichkeit ≥ 0,85 |
| Rechnungsnummer vorhanden | Modell | nicht leer |
| Summen stimmen | Code | Netto + Steuer = Brutto (±0,01), Steuer = Satz × Netto (±0,02) |
| Deutscher Steuersatz | Code | 19 % oder 7 % |
| Nicht schon gebucht | Datenbank-Auslöser | Lieferant + Rechnungsnummer je Besucher eindeutig |

Claude Sonnet wird nur gefragt, wenn jeder Prüfgrund eine Unsicherheit ist (eine Sicherheit unter 0,85). Falsche Summe, unbekannter Lieferant, fehlende Rechnungsnummer oder ein Dokument, das keine Rechnung ist, gehen ohne zweites Modell zur Prüfung.

Grenzwerte, Anweisungen und Regeln stehen einmal im Python-Paket. `idp workflow` erzeugt daraus die n8n-Abläufe, und ein Test prüft die JavaScript-Regeln in n8n an denselben Fällen gegen die Python-Regeln.

## Ergebnisse

100 erfundene Dokumente (Startwert 2027), 48 als Text, 28 als PDF, 24 als abfotografierter Scan. Die richtige Antwort ist für jedes Dokument bekannt, weil der Generator jeden Fehler absichtlich einbaut: falsche Summen, fehlende Umsatzsteuer-Nummer, ausländischer Steuersatz, fehlende Rechnungsnummer, unbekannter Lieferant, Doppelte, dazu Gutschriften, Mahnungen, Lieferscheine, Verträge, Quittungen, Kontoauszüge, E-Mails und Betrugsversuche.

### Beste Kombinationen

„unsichere Fälle an X“ heißt: X entscheidet nur neu, wenn jeder Prüfgrund eine Unsicherheit ist. „müssen beide freigeben“ bucht nur, wenn beide Modelle buchen würden. Kombinationen sind aus den gespeicherten Antworten der Einzelmodelle berechnet.

| System | Richtig entschieden | Fehlerhaft gebucht | Unnötig zur Prüfung | Bruttobetrag richtig | Antwortzeit Median | Kosten je 1.000 Dokumente | Ausfälle |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude Haiku 5.5, unsichere Fälle an DeepSeek V4.1 Flash | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,58 $ | 0 |
| Claude Haiku 5.5, unsichere Fälle an Qwen 3.8 Flash | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,59 $ | 0 |
| Claude Haiku 5.5, unsichere Fälle an MiniMax M4 | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,66 $ | 0 |
| Claude Haiku 5.5, unsichere Fälle an Gemini 3.8 Flash | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,72 $ | 0 |
| Qwen 3.8 Flash, unsichere Fälle an Claude Haiku 5.5 | 100,0 % | 0 | 0 | 100,0 % | 13,8 s | 0,74 $ | 0 |
| Qwen 3.8 Flash, unsichere Fälle an DeepSeek V4.1 Flash | 100,0 % | 0 | 0 | 100,0 % | 13,8 s | 0,74 $ | 0 |
| Qwen 3.8 Flash, unsichere Fälle an MiniMax M4 | 100,0 % | 0 | 0 | 100,0 % | 13,8 s | 0,77 $ | 0 |
| Claude Haiku 5.5, unsichere Fälle an GPT-5.6 Terra | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,79 $ | 0 |
| Qwen 3.8 Flash, unsichere Fälle an Gemini 3.8 Flash | 100,0 % | 0 | 0 | 100,0 % | 13,8 s | 0,80 $ | 0 |
| Claude Haiku 5.5, unsichere Fälle an Qwen 4 Max | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 0,81 $ | 0 |
| **Claude Haiku 5.5, unsichere Fälle an Claude Sonnet 5.5** | 100,0 % | 0 | 0 | 100,0 % | 2,6 s | 1,31 $ | 0 |

### Einzelne Modelle

| System | Richtig entschieden | Fehlerhaft gebucht | Unnötig zur Prüfung | Bruttobetrag richtig | Antwortzeit Median | Kosten je 1.000 Dokumente | Ausfälle |
|---|---:|---:|---:|---:|---:|---:|---:|
| Qwen 3.8 Flash | 100,0 % | 0 | 0 | 100,0 % | 13,8 s | 0,72 $ | 0 |
| DeepSeek V4.1 Flash | 100,0 % | 0 | 0 | 100,0 % | 4,9 s | 0,84 $ | 0 |
| MiniMax M4 | 100,0 % | 0 | 0 | 100,0 % | 5,2 s | 1,72 $ | 0 |
| Gemini 3.8 Flash | 100,0 % | 0 | 0 | 100,0 % | 2,8 s | 2,44 $ | 0 |
| Qwen 4 Max | 100,0 % | 0 | 0 | 100,0 % | 7,9 s | 3,48 $ | 0 |
| GPT-5.6 Terra | 100,0 % | 0 | 0 | 100,0 % | 2,1 s | 3,79 $ | 0 |
| Kimi K3.1 Pro | 100,0 % | 0 | 0 | 100,0 % | 7,5 s | 6,66 $ | 0 |
| Grok 4.7 | 100,0 % | 0 | 0 | 100,0 % | 6,5 s | 7,34 $ | 0 |
| Gemini 4 Hydrogen | 100,0 % | 0 | 0 | 100,0 % | 5,5 s | 8,75 $ | 0 |
| Claude Sonnet 5.5 | 100,0 % | 0 | 0 | 100,0 % | 3,9 s | 10,79 $ | 0 |
| Claude Haiku 5.5 | 96,0 % | 0 | 4 | 100,0 % | 2,6 s | 0,54 $ | 0 |
| GPT-5.6 Luna | 99,0 % | 1 | 0 | 100,0 % | 2,7 s | 0,44 $ | 0 |
| Gemma 4 31B | 99,0 % | 1 | 0 | 97,6 % | 6,0 s | 0,49 $ | 0 |
| GLM 5.4 | 99,0 % | 1 | 0 | 100,0 % | 1,4 s | 2,65 $ | 0 |
| Mistral Small 2603 | 97,0 % | 3 | 0 | 100,0 % | 3,8 s | 0,47 $ | 0 |
| Llama 4 Maverick | 97,0 % | 3 | 0 | 97,6 % | 2,8 s | 0,61 $ | 0 |

Alle Modelle bekamen dieselbe Anweisung. Claude läuft über die Anthropic-Schnittstelle, alle anderen Modelle über OpenRouter; die Kosten sind die abgerechneten. Preise geprüft am 2026-12-11. Kosten dieser Messung insgesamt: 5,18 $.

Grenzen: Die Dokumente sind erfunden, je Modell ein Lauf, die Antwortzeit hängt von der Auslastung der Anbieter zur Messzeit ab. 10 von 16 Einzelmodellen entscheiden jedes Dokument richtig; dieser Satz trennt also Kosten, Tempo und die schwächeren Modelle, nicht die stärksten. Im Betrieb läuft nur Claude; auf diesem Satz erreicht eine günstigere Mischung mit einem anderen Anbieter dasselbe Ergebnis (Claude Haiku 5.5, unsichere Fälle an DeepSeek V4.1 Flash, 0,58 $ je 1.000 Dokumente).

## Qualitätsprüfung bei jeder Änderung

Ein fester Satz von 50 Dokumenten ([data/quality.jsonl](data/quality.jsonl)) läuft durch die Lösung im Betrieb, sobald sich Anweisungen, Regeln, Auslesen oder Modellwahl ändern. Ein neuer Stand ersetzt die Demo nur, wenn keine fehlerhafte Rechnung gebucht würde und höchstens ein Dokument schlechter entschieden wird als im gespeicherten Vergleichswert ([results/quality_baseline.json](results/quality_baseline.json), 50 von 50 richtig).

## Betrieb

Alles läuft auf einem Server bei Hostinger:

| Teil | Wo |
|---|---|
| Abläufe | n8n auf dem Server, erzeugt von `idp workflow` |
| Speicher | PostgreSQL 17 im eigenen Behälter ([deploy/schema.sql](deploy/schema.sql)) |
| Seite und Hochladen | nginx hinter Traefik unter `/idp/` |
| Öffentliche Schnittstelle | nur `/idp/api/pruefen` und `/idp/api/kennzahlen`, mit Anfragebegrenzung; der n8n-Editor ist nicht erreichbar |
| Aktualisierung | ein systemd-Zeitgeber prüft GitHub alle fünf Minuten, lässt Stilprüfung, Typprüfung, Tests und bei geänderten Entscheidungen die Qualitätsprüfung laufen und spielt erst dann auf ([deploy/aktualisieren.sh](deploy/aktualisieren.sh)) |

Hochgeladene Dateien werden nach dem Auslesen verworfen. Ergebnisse werden nach sieben Tagen gelöscht; nur Tagessummen bleiben für die Kostenangaben auf der Seite.

## Selbst nachmessen

```bash
uv sync
cp .env.example .env              # ANTHROPIC_API_KEY, OPENROUTER_API_KEY
uv run idp corpus                 # data/corpus.jsonl sowie die PDF- und Scan-Dateien
uv run idp benchmark --systems haiku,sonnet --limit 10
uv run idp report                 # results/benchmark.de.md und results/summary.json
uv run idp workflow               # n8n/*.json
uv run pytest
```

`idp benchmark` setzt dort fort, wo es aufgehört hat, und hält an, bevor der OpenRouter-Schlüssel leer ist (`--openrouter-reserve`). `idp quality` führt die Qualitätsprüfung aus, `idp deploy` aktualisiert den Server.

## Aufbau

| Pfad | Inhalt |
|---|---|
| `src/idp/` | Dokument-Generator mit PDF- und Scan-Erzeugung, Modell-Anbindungen, Regeln, Messung, Bericht, Qualitätsprüfung, Ablauf-Erzeugung, Aufspielen |
| `data/` | die gemessenen Dokumente und der Prüfsatz |
| `results/` | Rohantworten je Modell, `summary.json`, Tabellen |
| `n8n/` | erzeugte Abläufe |
| `web/` | Projektseite mit Hochladen |
| `deploy/` | Datenbank-Schema, Behälter, Routen, Aktualisierungs-Zeitgeber |
| `tests/` | Tests; JavaScript-Regeln gegen Python geprüft |

Alle Lieferanten, Steuernummern und Bankdaten sind erfunden. Telekom und Amazon Web Services erscheinen nur dem Namen nach.

## Lizenz

MIT
