"""
test_pipeline.py — End-to-end test: parse receipts -> store -> aggregate -> shopping list
"""

import os
import sys
from pathlib import Path
import aldi_parser_shim as aldi_parser
import kroger_parser_shim as kroger_parser
import meijer_parser_shim as meijer_parser
import datastore
import aggregate


def find_receipts():
    """Regression sample set used by pipeline assertions.

    Extra receipts (9.30, 10.x, etc.) live in the folder for the dashboard
    but are excluded here so Aug $68.31 / Sep $108.67 / trips==7 stay locked.
    """
    aldi_files = sorted(f for f in ('Aldi 8.17.txt', 'Aldi 9.1.txt') if os.path.exists(f))
    kroger_files = sorted(
        f for f in (
            'kroger-8.23.txt', 'kroger-8.26-am.txt', 'kroger-8.26-pm.txt',
            'kroger-9.14.txt',
        ) if os.path.exists(f)
    )
    meijer_files = sorted(f for f in ('Meijer 12.6.txt',) if os.path.exists(f))
    return aldi_files, kroger_files, meijer_files


def detect_store(filename):
    lower = filename.lower()
    if 'aldi' in lower:
        return 'aldi'
    elif 'kroger' in lower:
        return 'kroger'
    elif 'meijer' in lower:
        return 'meijer'
    else:
        raise ValueError(f"Cannot determine store from filename: {filename}")


def parse_receipt(fname, store):
    """Parse a receipt and return a dict matching datastore.add_receipt expectations."""
    with open(fname, 'r', encoding='utf-8') as f:
        text = f.read()

    if store == 'aldi':
        result = aldi_parser.parse_receipt(text)
        # AldiReceipt object: .items (list of AldiItem), .subtotal, .reconciles
        items = result.items
        subtotal = result.subtotal
        reconciles = result.reconciles
        tax = round(subtotal - sum(i.line_total for i in items), 2) if subtotal else 0
    elif store == 'meijer':
        result = meijer_parser.parse_receipt(text)
        items = result['items']
        subtotal = result['subtotal']
        reconciles = result['reconciles']
        tax = 0.0  # sample has TAX 0.00
    else:
        result = kroger_parser.parse_receipt(text)
        # Kroger returns dict: items, subtotal, printed_subtotal, printed_tax, reconciles
        items = result['items']
        subtotal = result['subtotal']
        reconciles = result['reconciles']
        # Prefer explicit printed_tax; fall back to balance - subtotal
        tax = result.get('printed_tax')
        if tax is None:
            bal = result.get('printed_balance')
            tax = round((bal or 0) - subtotal, 2) if bal is not None else 0.0
        tax = round(float(tax or 0), 2)
    # Normalize via aggregate (SKU for Aldi/Meijer, alias-expanded key for Kroger,
    # NON_FOOD_KEYWORDS re-check for shampoo etc.)
    store_upper = store.upper()
    normalized = []
    for item in items:
        n = aggregate.normalize_item(item, store_upper)
        normalized.append({
            'item_key': n['item_key'],
            'name': n['display_name'],
            'sku': n.get('sku'),
            'qty': n['qty'],
            'unit_price': n.get('unit_price'),
            'line_total': n['line_total'],
            'tax_code': n.get('tax_code'),
            'is_food': n['is_food'],
        })

    # trip_id distinguishes same-day trips (e.g. kroger-8.26-am vs kroger-8.26-pm)
    return {
        'store': store,
        'date': extract_date(fname),
        'trip_id': Path(fname).stem,
        'items': normalized,
        'subtotal': subtotal,
        'tax': round(tax, 2),
        'total': round(subtotal + tax, 2),
        'reconciled': reconciles,
        'filename': fname,
    }


def extract_date(filename):
    import re
    m = re.search(r'(\d{1,2})\.(\d{1,2})', filename)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        return f"2025-{month:02d}-{day:02d}"
    return "2025-01-01"


def run_pipeline():
    print("=" * 60)
    print("GROCERY TRACKING PIPELINE TEST")
    print("=" * 60)

    aldi_files, kroger_files, meijer_files = find_receipts()
    print(f"\nFound {len(aldi_files)} Aldi receipts: {aldi_files}")
    print(f"Found {len(kroger_files)} Kroger receipts: {kroger_files}")
    print(f"Found {len(meijer_files)} Meijer receipts: {meijer_files}")

    # --- STEP 1: Parse every receipt ---
    print("\n--- STEP 1: Parsing receipts ---")
    parsed_receipts = []

    for fname in aldi_files + kroger_files + meijer_files:
        store = detect_store(fname)
        result = parse_receipt(fname, store)
        line_sum = round(sum(i['line_total'] for i in result['items']), 2)
        print(f"  {fname:25s} | {store:6s} | {len(result['items']):2d} items | subtotal=${result['subtotal']:.2f} | reconciled={result['reconciled']}")
        parsed_receipts.append(result)

    print(f"\nAll {len(parsed_receipts)} receipts parsed.")

    # --- STEP 2: Load into datastore ---
    print("\n--- STEP 2: Loading into datastore ---")
    datastore.save_receipts([])
    datastore.save_monthly_spending({})
    datastore.save_item_history([])

    for r in parsed_receipts:
        datastore.add_receipt(r)
        print(f"  Stored: {r['filename']} ({r['store']}, {r['date']}, ${r['subtotal']:.2f})")

    # --- STEP 3: Verify stored data ---
    print("\n--- STEP 3: Verifying aggregates ---")
    monthly_raw = datastore.load_monthly_spending()
    item_hist = datastore.load_item_history()
    frequencies = datastore.get_item_frequencies()

    # Food-only monthly (locked spend metric) from item history
    monthly = {}
    for e in item_hist:
        if not e.get('is_food', True):
            continue
        mk = (e.get('date') or '')[:7]
        if not mk:
            continue
        monthly.setdefault(mk, {'food': 0.0, 'by_store': {}})
        amt = float(e.get('price') or 0)
        monthly[mk]['food'] = round(monthly[mk]['food'] + amt, 2)
        st = e.get('store') or 'unknown'
        monthly[mk]['by_store'][st] = round(monthly[mk]['by_store'].get(st, 0.0) + amt, 2)

    for month in sorted(monthly.keys()):
        actual = monthly[month].get('food', 0.0)
        by_store = monthly[month].get('by_store', {})
        print(f"  {month} food spend: ${actual:.2f}  by_store={by_store}")

    print(f"  Total item-history rows: {len(item_hist)}")
    shampoo = [e for e in item_hist if 'SHAMPOO' in e.get('name', '').upper()]
    bags = [e for e in item_hist if 'BAG' in e.get('name', '').upper()]
    print(f"  Shampoo in history: {[(e['name'], e.get('is_food')) for e in shampoo]}")
    print(f"  Bags in history: {[(e['name'], e.get('is_food')) for e in bags]}")

    # --- Assertions (regression guards) ---
    print("\n--- ASSERTIONS ---")
    aug = monthly.get('2025-08', {}).get('food', 0.0)
    sep = monthly.get('2025-09', {}).get('food', 0.0)
    dec = monthly.get('2025-12', {}).get('food', 0.0)
    total_trips = frequencies[0]['total_trips'] if frequencies else 0

    assert abs(aug - 68.31) < 0.01, f"August food expected $68.31, got ${aug}"
    print(f"  PASS  August food == $68.31 (got ${aug:.2f})")

    assert abs(sep - 108.67) < 0.01, f"September food expected $108.67, got ${sep}"
    print(f"  PASS  September food == $108.67 (got ${sep:.2f})")

    assert abs(dec - 33.54) < 0.01, f"December food expected $33.54, got ${dec}"
    print(f"  PASS  December food == $33.54 (got ${dec:.2f})")

    assert total_trips == 7, f"Expected 7 distinct trips, got {total_trips}"
    print(f"  PASS  total_trips == 7")

    assert len(shampoo) >= 1, "Shampoo missing from item history"
    assert all(e.get('is_food') is False for e in shampoo), \
        f"Shampoo must be non-food, got {[(e['name'], e.get('is_food')) for e in shampoo]}"
    print(f"  PASS  shampoo is non-food ({len(shampoo)} history row(s))")

    # Duplicate lines on one receipt must still count as 1 trip
    # BAR-S FRANKS appears twice on kroger-8.23 → trip_count must be 1
    franks = [f for f in frequencies if 'FRANK' in f['name'].upper()]
    for f in franks:
        assert f['trip_count'] == 1, \
            f"{f['name']} appears on 1 trip but trip_count={f['trip_count']}"
        print(f"  PASS  {f['name']}: trip_count=1 (duplicate lines collapsed)")

    # --- Human-name grouping (approved 2026-12-07) ---
    by_key = {f['item_key']: f for f in frequencies}
    by_name = {}
    for f in frequencies:
        by_name.setdefault(f['name'].strip().lower(), []).append(f)

    def _hist_totals(item_key):
        rows = [e for e in item_hist if e.get('item_key') == item_key]
        qty = sum(e.get('qty') or 0 for e in rows)
        total = round(sum(float(e.get('price') or 0) for e in rows), 2)
        trips = {e.get('trip_id') or e.get('date') for e in rows}
        return qty, total, len(trips)

    # Frozen Pizza: 3 Meijer lines → 1 row, qty 4, $19.48, 1 trip
    assert 'FROZEN PIZZA' in by_key, "Frozen Pizza missing from frequencies"
    fp = by_key['FROZEN PIZZA']
    assert fp['trip_count'] == 1, f"Frozen Pizza trip_count={fp['trip_count']}"
    qty, total, ntrips = _hist_totals('FROZEN PIZZA')
    assert qty == 4, f"Frozen Pizza qty expected 4, got {qty}"
    assert abs(total - 19.48) < 0.01, f"Frozen Pizza total expected $19.48, got ${total}"
    print(f"  PASS  Frozen Pizza: 1 row, trip_count=1, qty=4, ${total:.2f}")

    # Ice Cream: 2 lines → 1 row, qty 2, $5.98
    assert 'ICE CREAM' in by_key, "Ice Cream missing from frequencies"
    qty, total, ntrips = _hist_totals('ICE CREAM')
    assert by_key['ICE CREAM']['trip_count'] == 1
    assert qty == 2 and abs(total - 5.98) < 0.01
    print(f"  PASS  Ice Cream: 1 row, trip_count=1, qty=2, ${total:.2f}")

    # Campbell's Soup: 2 SKUs → 1 row
    soup_rows = [f for f in frequencies if "CAMPBELL" in f['name'].upper() and "SOUP" in f['name'].upper()]
    assert len(soup_rows) == 1, f"Campbell's Soup expected 1 row, got {len(soup_rows)}: {soup_rows}"
    print(f"  PASS  Campbell's Soup: exactly 1 frequency row")

    # Microwave Rice: RTS Rice + Ready Rice on Aldi 9.1 → 1 row, qty 8, $8.72
    assert 'MICROWAVE RICE' in by_key, "Microwave Rice missing"
    assert by_key['MICROWAVE RICE']['trip_count'] == 1
    qty, total, ntrips = _hist_totals('MICROWAVE RICE')
    assert qty == 8, f"Microwave Rice qty expected 8, got {qty}"
    assert abs(total - 8.72) < 0.01, f"Microwave Rice total expected $8.72, got ${total}"
    leftover = [f for f in frequencies
                if f['item_key'] in ('RTS RICE', 'READY TO SERVE RICE', 'READY RICE')
                or f['name'].strip().upper() in (
                    'RTS RICE', 'READY TO SERVE RICE', 'READY RICE')]
    assert not leftover, f"microwave-rice alias leftover: {leftover}"
    print(f"  PASS  Microwave Rice: 1 row, trip_count=1, qty=8, ${total:.2f}; no Ready/RTS Rice row")

    # Hotdogs vs Hot Dog Buns
    assert 'HOTDOGS' in by_key, "Hotdogs missing"
    assert by_key['HOTDOGS']['trip_count'] == 1
    bun_keys = [f for f in frequencies if 'BUN' in f['item_key'].upper() and 'HOT' in f['item_key'].upper()]
    assert bun_keys, "Hot Dog Buns should remain a separate row"
    assert 'HOTDOGS' not in {f['item_key'] for f in bun_keys}
    print(f"  PASS  Hotdogs separate from Hot Dog Buns")

    # No duplicate display names in top-15 (case-insensitive)
    top15_names = [f['name'].strip().lower() for f in frequencies[:15]]
    assert len(top15_names) == len(set(top15_names)), \
        f"Duplicate display names in top 15: {top15_names}"
    print(f"  PASS  no duplicate display names in top-15 frequency dump")

    # --- STEP 4: Shopping list ---
    print("\n--- STEP 4: Shopping list (threshold=30%) ---")
    print(f"  (total trips = {total_trips})")
    sl = datastore.get_shopping_list(threshold=30.0)
    if sl:
        print(f"  {'ITEM':35s} {'BOUGHT ON':>14s} {'FREQ%':>7s} {'AVG QTY':>8s}")
        print("  " + "-" * 70)
        for entry in sorted(sl, key=lambda e: (-e['frequency_pct'], -e['trip_count'])):
            bought = f"{entry['trip_count']} of {entry['total_trips']} trips"
            print(f"  {entry['name'][:35]:35s} {bought:>14s} {entry['frequency_pct']:>6.1f}% {entry['avg_qty']:>8.1f}")
    else:
        print("  (empty — no items appear on >= 30% of trips)")

    # Full frequency dump for eyeballing
    print("\n--- All item frequencies (top 15) ---")
    print(f"  {'ITEM':35s} {'BOUGHT ON':>14s} {'FREQ%':>7s} {'FOOD':>5s}")
    print("  " + "-" * 70)
    for entry in frequencies[:15]:
        bought = f"{entry['trip_count']} of {entry['total_trips']} trips"
        food = "Y" if entry.get('is_food', True) else "N"
        print(f"  {entry['name'][:35]:35s} {bought:>14s} {entry['frequency_pct']:>6.1f}% {food:>5s}")

    print("\n" + "=" * 60)
    print("PIPELINE TEST COMPLETE — ALL ASSERTIONS PASSED")
    print("=" * 60)


if __name__ == '__main__':
    run_pipeline()
