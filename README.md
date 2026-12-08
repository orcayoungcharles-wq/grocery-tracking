# Grocery Tracking

Personal Aldi + Kroger + Meijer receipt tracker: parse text receipts → food-only monthly spend → frequency shopping list → Streamlit dashboard.

## Status

Working end-to-end on sample receipts (Aldi + Kroger + Meijer). Dashboard supports **weekly** and monthly views. Use the **Backup** page to export/import JSON so data survives Streamlit Cloud restarts (`data/` is gitignored and ephemeral on Cloud).

| Layer | Status |
|-------|--------|
| Format audit + locked decisions | `audit.md`, `decisions.md` |
| Aldi parser (SKU, child qty lines, tax codes) | `aldi-parser.py` |
| Kroger parser (savings denylist, abbreviations, non-food keywords) | `kroger-parser.py` |
| Meijer parser (multi-buy child lines, sale was/now; identity via human name) | `meijer-parser.py` |
| Pure aggregation (normalize / merge / monthly summary) | `aggregate.py` |
| JSON datastore + item frequency / shopping list | `datastore.py` |
| Streamlit UI | `app.py` |
| Unit tests | `test_aggregate.py` |
| E2E pipeline test | `test_pipeline.py` |
| Live OCR (Gemini REST) | `ocr.py` — photo/PDF/camera → text |

## Quick start

```bash
pip install -r requirements.txt
python test_pipeline.py          # E2E: parse → store → assert $68.31 / $108.67 / $33.54
python -m pytest test_aggregate.py -v
streamlit run app.py             # Dashboard / Shopping List / Upload
```

Upload page accepts `.txt` receipt text (or paste). Photos/PDFs use Gemini OCR when a key is configured.

## Locked rules (see `decisions.md`)

- **Spend metric:** food merchandise subtotal only (no tax, rounding, bags, shampoo).
- **Identity (all stores):** `human_name_key(name)` — what a person would call it (e.g. Frozen Pizza, Microwave Rice, Hotdogs). Store is a stats dimension only; SKU/code is background passthrough.
- **Do not subtract** Kroger `SC KROGER SAVINGS` or Meijer `was X now` — the printed line price is what you paid.
- **Aldi / Meijer child lines** (`N x unit_price` / `N @ unit`) merge into the parent; never emit as items.
- Every parse exposes `reconciles` (line sum vs printed subtotal/total).

## Sample numbers (pipeline assertions)

- August food: **$68.31** (Aldi $18.60 + Kroger $49.71)
- September food: **$108.67** (Aldi $96.89 + Kroger $11.78; shampoo excluded)
- December food: **$33.54** (Meijer sample)
- 7 distinct trips; duplicate lines on one receipt count as one trip

## Layout

```
aldi-parser.py / kroger-parser.py / meijer-parser.py
*_parser_shim.py                    # import helpers (hyphenated filenames)
aggregate.py                        # pure normalize / merge / monthly_summary
datastore.py                        # JSON under data/
app.py                              # Streamlit
test_aggregate.py / test_pipeline.py
audit.md / decisions.md             # design ground truth
*.txt                               # sample OCR text
```

## Next (optional)

1. More Meijer receipts (produce-by-weight, BOGO edge cases).
2. Category keywords layer on top of `normalize_item`.
