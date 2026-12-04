# Bank Categorizer

A personal side project: a small web app that reads my monthly bank and
credit-card statements (PDF), sorts every expense into categories with free,
local machine-learning models, and shows where the money goes over the year.

Everything runs on my own laptop. No statement, transaction or merchant name is
sent anywhere.

## Features

- **Drop in up to 12 statements**, one per month. Each becomes a tile that
  shows the month and the balance. The grid resizes as months are added.
- **Click a month** to open it full screen: spending, payments, balance,
  a category breakdown with sub-categories, daily spending and the full
  transaction list (searchable, filterable).
- **Overview deck**: total expenses, average expense per month, months
  loaded out of 12.
- **Group analysis** across all loaded months:
  - spending per month, grouped by category, sub-category or merchant,
    measured as total, count or average per purchase
  - a trend table comparing the latest month with the earlier average
  - closing balance over time
  - spending by weekday, part of the month or purchase size
  - recurring merchants (subscriptions and habits)
- **ML categorizing, no keyword lists.** Categories and sub-categories are
  described in plain language in [`taxonomy.json`](taxonomy.json); the models
  decide which one fits each merchant.
- **Learns from corrections.** Click a transaction's category to fix it. The
  fix applies to that merchant in every month, now and in future uploads.
- **Terminal version** for quick checks.

## Getting started

Requirements: Python 3.12+ and about 7 GB of free disk space for the models.
Developed on an Apple Silicon Mac (the language model runs on the GPU via
Metal); it also runs on CPU, just slower.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Open http://127.0.0.1:8000 and drop in your statement PDFs.

The first start downloads two models from Hugging Face (about 6.5 GB, cached
in `~/.cache/huggingface`); after that the app works offline. Each start takes
roughly 15–40 seconds to load the models; the status pill in the top-right
corner shows when they are ready.

Terminal version:

```bash
.venv/bin/python categorize_statement.py statement.pdf [more.pdf ...]
.venv/bin/python categorize_statement.py --debug statement.pdf   # show the raw PDF lines
```

## How categorizing works

For every distinct merchant (`EDEKA 5510` and `EDEKA 5484` both count as
`edeka`):

1. **Memory.** A merchant I corrected, or one the model already labelled, is
   answered instantly from `data/merchant_memory.json`.
2. **Similar names.** A multilingual sentence-embedding model
   ([`paraphrase-multilingual-MiniLM-L12-v2`](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2))
   matches merchants whose names are nearly identical to a remembered one.
3. **Local LLM.** [`Qwen2.5-3B-Instruct`](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct)
   reads the statement line, recognizes the merchant from its own knowledge
   (Edeka is a supermarket, Flix is a coach company, Lime is e-scooters) and
   picks the best "Category › Sub-category". The answer is snapped to a real
   taxonomy entry and remembered.
4. **Embedding fallback.** With the LLM switched off, the embedding model
   matches the merchant name to the closest sub-category description.

Money coming in (payments, refunds) is kept apart under "Payments & Credits"
and never counted as spending.

On my first real statement this got 22 of 24 merchants right with no
corrections; the rest took one click each.

### Settings

| Environment variable | Effect |
|---|---|
| `CATEGORIZER_LLM=off` | Embeddings only: much faster and lighter, less accurate |
| `CATEGORIZER_LLM_MODEL=Qwen/Qwen2.5-1.5B-Instruct` | Smaller LLM (about 3 GB), a bit less accurate |
| `CATEGORIZER_EMBED_MODEL=<hugging face id>` | A different sentence-embedding model |

To change the categories, edit [`taxonomy.json`](taxonomy.json) and restart.
Keep the `Payments & Credits` and `Other` categories.

## Supported statements

Built and tested against a German credit-card statement (Advanzia /
Gebührenfrei Mastercard). Other statements work when each transaction is one
line starting with a date (`03.08.2026`, `03/08/26`) and ending with an amount
(`15,79`, `1.234,56`), with purchases positive. Bank-account statements that
show spending as negative, separate debit/credit columns, other date formats
and scanned PDFs are not supported yet; see the roadmap.

## Project structure

| File | What it does |
|---|---|
| [`app.py`](app.py) | Flask server and JSON API |
| [`statement_parser.py`](statement_parser.py) | PDF → transactions, billing period, month, opening/closing balance |
| [`ml_categorizer.py`](ml_categorizer.py) | The categorizing pipeline (memory → similarity → LLM → embeddings) |
| [`taxonomy.json`](taxonomy.json) | Categories and sub-categories with descriptions |
| [`templates/index.html`](templates/index.html) | The single-page UI: grid, detail view, deck, analysis |
| [`categorize_statement.py`](categorize_statement.py) | Terminal version |

API (all local):

| Endpoint | Purpose |
|---|---|
| `POST /api/statements` | Upload one PDF (`statement` form field), get the parsed and categorized statement as JSON |
| `POST /api/corrections` | Save a category correction for a merchant |
| `GET /api/taxonomy` | The category tree |
| `GET /api/status` | Model loading status |

## Privacy

- The server listens only on `127.0.0.1`.
- Uploaded PDFs are read in memory and never written to disk.
- Parsed statements live only in the browser's local storage ("Clear all"
  removes them).
- The only file the server writes is `data/merchant_memory.json`
  (merchant → category), which is git-ignored.
- Charts load Chart.js from a CDN; no statement data is sent with that request.

## Roadmap

- [ ] Read any statement PDF: other banks, date and amount formats,
      debit/credit columns, bank accounts, scanned PDFs
- [ ] Recognize whether a PDF is a statement at all
- [ ] Budgets per category
- [ ] Export the analysis (CSV / PDF)

## Version history

- **v1.0**: ML categorizing with Hugging Face models, categories with
  sub-categories, multi-statement grid, overview deck and group analysis.
- **v0**: single statement, keyword rules.
