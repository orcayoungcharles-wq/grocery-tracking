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
    """Canonical cleaned sample set (11 trips, all 2026).

    Includes later Aldi/Kroger trips that were missing from the old 7-trip lock
    so seed / live data can match. Locked food subsets still assert:
    Aug $68.31, Sep Aldi 9.1 + Kroger 9.14 = $108.67, Dec $33.54.
    """
    aldi_files = sorted(
        f for f in (
            'Aldi 8.17.txt', 'Aldi 9.1.txt', 'Aldi 9.30.txt',
            'Aldi 10.10.txt', 'Aldi 10.25.txt',
        ) if os.path.exists(f)
    )
    kroger_files = sorted(
        f for f in (
            'kroger-8.23.txt', 'kroger-8.26-am.txt', 'kroger-8.26-pm.txt',
            'kroger-9.14.txt',
        ) if os.path.exists(f)
    )
    # Note: kroger-9.24.txt is a real distinct trip ($17.98 on 09/24/26) but
    # is not in the Charlie-approved 11-row cleaned seed; leave out of pipeline.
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
    """Prefer printed MM/DD/YY on the receipt (YY -> 2000+YY); else filename M.D -> 2026."""
    import re
    path = Path(filename)
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", text)
        if m:
            month, day, yraw = int(m.group(1)), int(m.group(2)), int(m.group(3))
            year = yraw if yraw >= 100 else 2000 + yraw
            return f"{year}-{month:02d}-{day:02d}"
    m = re.search(r"(\d{1,2})[._-](\d{1,2})", path.name)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        return f"2026-{month:02d}-{day:02d}"
    # camera / undated fallback
    if "camera" in path.name.lower():
        return "2026-11-06"
    return "2026-01-01"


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
        datastore.add_receipt(r, push_seed=False)
        print(f"  Stored: {r['filename']} ({r['store']}, {r['date']}, ${r['subtotal']:.2f})")

    # Camera trip exists only in seed (uploaded photo), not as a .txt sample
    seed_path = Path('seed_backup.json')
    if seed_path.exists():
        import json
        seed = json.loads(seed_path.read_text(encoding='utf-8'))
        for r in seed.get('receipts') or []:
            tid = str(r.get('trip_id') or '')
            if tid == 'camera' or str(r.get('filename') or '').startswith('camera'):
                r = dict(r)
                r['date'] = '2026-11-06'
                if datastore.add_receipt(r, push_seed=False):
                    print(f"  Stored: camera (kroger, 2026-11-06, ${float(r.get('subtotal') or 0):.2f})")
                break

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
    # Food months (all dates are 2026 after year-bug fix)
    aug = monthly.get('2026-08', {}).get('food', 0.0)
    dec = monthly.get('2026-12', {}).get('food', 0.0)
    total_trips = frequencies[0]['total_trips'] if frequencies else 0
    n_receipts = len(datastore.load_receipts())

    assert abs(aug - 68.31) < 0.01, f"August food expected $68.31, got ${aug}"
    print(f"  PASS  August food == $68.31 (got ${aug:.2f})")

    # Locked subset: Aldi 9.1 + Kroger 9.14 food only (not full September)
    subset = 0.0
    for e in item_hist:
        if not e.get('is_food', True):
            continue
        if e.get('date') in ('2026-09-01', '2026-09-14'):
            subset = round(subset + float(e.get('price') or 0), 2)
    assert abs(subset - 108.67) < 0.01, f"Sep subset (9.1+9.14) food expected $108.67, got ${subset}"
    print(f"  PASS  September food subset (Aldi 9.1 + Kroger 9.14) == $108.67 (got ${subset:.2f})")

    assert abs(dec - 33.54) < 0.01, f"December food expected $33.54, got ${dec}"
    print(f"  PASS  December food == $33.54 (got ${dec:.2f})")

    assert n_receipts == 11, f"Expected 11 receipts, got {n_receipts}"
    assert total_trips == 11, f"Expected 11 distinct trips, got {total_trips}"
    print(f"  PASS  11 receipts / 11 trips")

    # No 2025 dates
    bad_years = [r for r in datastore.load_receipts() if str(r.get('date') or '').startswith('2025')]
    assert not bad_years, f"Found 2025-dated receipts: {bad_years}"
    print(f"  PASS  no 2025-dated receipts")

    # No exact duplicates
    from collections import Counter
    idents = []
    for r in datastore.load_receipts():
        idents.append(datastore._receipt_identity(r))
    dupes = [k for k,v in Counter(idents).items() if v > 1]
    assert not dupes, f"Duplicate receipts: {dupes}"
    print(f"  PASS  no duplicate (date, store, trip_id, subtotal)")

    # Month SUBTOTAL rollups (Charlie target)
    from collections import defaultdict
    month_sub = defaultdict(float)
    for r in datastore.load_receipts():
        month_sub[r['date'][:7]] += float(r.get('subtotal') or 0)
    expected_sub = {
        '2026-08': 68.31,
        '2026-09': 253.31,
        '2026-10': 73.63,
        '2026-11': 23.85,
        '2026-12': 33.54,
    }
    for mk, exp in expected_sub.items():
        got = round(month_sub.get(mk, 0.0), 2)
        assert abs(got - exp) < 0.01, f"{mk} subtotal expected ${exp}, got ${got}"
        print(f"  PASS  {mk} subtotal == ${exp} (got ${got:.2f})")

    assert len(shampoo) >= 1, "Shampoo missing from item history"
    assert all(e.get('is_food') is False for e in shampoo), \
        f"Shampoo must be non-food, got {[(e['name'], e.get('is_food')) for e in shampoo]}"
    print(f"  PASS  shampoo is non-food ({len(shampoo)} history row(s))")

    # Duplicate lines on one receipt must still count as 1 trip per receipt.
    # BAR-S FRANKS appears twice on kroger-8.23; after frank→HOTDOGS alias the
    # Kroger trip still contributes only once to Hotdogs trip_count.
    # --- Human-name grouping (approved 2026-12-07 / extended 2026-12-23) ---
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

    # Frozen Pizza: Meijer 3 lines (qty 4, $19.48) + Aldi "RC Chs or Pep" (qty 2, $8.98)
    assert 'FROZEN PIZZA' in by_key, "Frozen Pizza missing from frequencies"
    fp = by_key['FROZEN PIZZA']
    assert fp['trip_count'] == 2, f"Frozen Pizza trip_count expected 2 (Meijer+Aldi), got {fp['trip_count']}"
    qty, total, ntrips = _hist_totals('FROZEN PIZZA')
    assert qty == 6, f"Frozen Pizza qty expected 6 (4 Meijer + 2 Aldi RC), got {qty}"
    assert abs(total - 28.46) < 0.01, f"Frozen Pizza total expected $28.46, got ${total}"
    # No leftover Aldi abbreviation row
    leftover_rc = [f for f in frequencies if f['item_key'] == 'RC CHS OR PEP'
                   or f['name'].strip().upper() == 'RC CHS OR PEP']
    assert not leftover_rc, f"RC Chs or Pep should merge into Frozen Pizza: {leftover_rc}"
    print(f"  PASS  Frozen Pizza: Meijer+Aldi RC, trips=2, qty=6, ${total:.2f}")

    # Unit-style checks for human_name_key pizza rule (not in sample receipts)
    k, d = aggregate.human_name_key("DIGIORNO PEPPERONI PIZZA")
    assert (k, d) == ("FROZEN PIZZA", "Frozen Pizza"), f"DIGIORNO expected FROZEN PIZZA, got {(k, d)}"
    k, d = aggregate.human_name_key("PIZZA ROLLS")
    assert k != "FROZEN PIZZA", f"PIZZA ROLLS must not join Frozen Pizza, got {k}"
    k, d = aggregate.human_name_key("PIZZA SAUCE")
    assert k != "FROZEN PIZZA", f"PIZZA SAUCE must not join Frozen Pizza, got {k}"
    k, d = aggregate.human_name_key("RC Chs or Pep")
    assert (k, d) == ("FROZEN PIZZA", "Frozen Pizza"), f"RC Chs or Pep expected FROZEN PIZZA, got {(k, d)}"
    print("  PASS  pizza aliases: DIGIORNO/RC → Frozen Pizza; ROLLS/SAUCE stay separate")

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

    # Microwave Rice: all RTS/Ready Rice pouch lines merge to one human row
    assert 'MICROWAVE RICE' in by_key, "Microwave Rice missing"
    qty, total, ntrips = _hist_totals('MICROWAVE RICE')
    assert qty >= 8, f"Microwave Rice qty expected >= 8, got {qty}"
    leftover = [f for f in frequencies
                if f['item_key'] in ('RTS RICE', 'READY TO SERVE RICE', 'READY RICE')
                or f['name'].strip().upper() in (
                    'RTS RICE', 'READY TO SERVE RICE', 'READY RICE')]
    assert not leftover, f"microwave-rice alias leftover: {leftover}"
    print(f"  PASS  Microwave Rice: 1 row, trips={by_key['MICROWAVE RICE']['trip_count']}, qty={qty}, ${total:.2f}; no Ready/RTS Rice row")

    # Hotdogs (includes franks) vs Hot Dog Buns vs Hamburger Buns
    assert 'HOTDOGS' in by_key, "Hotdogs missing"
    # Aldi 12oz Hot Dogs + Uncured Beef Frank + Kroger BAR-S FRANKS → multi-trip
    assert by_key['HOTDOGS']['trip_count'] >= 2, \
        f"Hotdogs should span multiple trips after frank merge, got {by_key['HOTDOGS']['trip_count']}"
    leftover_franks = [f for f in frequencies
                       if f['item_key'] in ('BAR-S FRANKS', 'UNCURED BEEF FRANK')
                       or 'FRANK' in f['item_key']]
    assert not leftover_franks, f"franks should merge into Hotdogs: {leftover_franks}"
    assert 'HOT DOG BUNS' in by_key, "Hot Dog Buns missing"
    assert 'HAMBURGER BUNS' in by_key, "Hamburger Buns missing"
    assert by_key['HOT DOG BUNS']['item_key'] != 'HOTDOGS'
    assert by_key['HAMBURGER BUNS']['item_key'] != 'HOT DOG BUNS'
    leftover_blpk = [f for f in frequencies if f['item_key'] == 'BLPK HOT DOG BUNS']
    assert not leftover_blpk, f"BLPK Hot Dog Buns should merge: {leftover_blpk}"
    # Ball Park Fran (Meijer) → Hotdogs; Ball Park Buns / BLPK HMBRGR BUNS → Hamburger Buns
    for raw in ("Ball Park Fran", "BALL PARK FRAN", "BALL PARK FRANKS", "BLPK FRANKS"):
        assert aggregate.human_name_key(raw)[0] == "HOTDOGS", f"{raw!r} should be HOTDOGS"
    for raw in ("Ball Park Buns", "BALL PARK BUNS", "Blpk Hmbrgr Buns", "BLPK HMBRGR BUNS"):
        assert aggregate.human_name_key(raw) == ("HAMBURGER BUNS", "Hamburger Buns"), \
            f"{raw!r} should be HAMBURGER BUNS"
    assert aggregate.human_name_key("Hot Dog Buns")[0] == "HOT DOG BUNS"
    assert aggregate.human_name_key("BLPK HOT DOG BUNS")[0] == "HOT DOG BUNS"
    assert not [f for f in frequencies if f['item_key'] in (
        'BALL PARK FRAN', 'BALL PARK BUNS', 'BLPK HMBRGR BUNS', 'BLPK FRANKS')]
    print(f"  PASS  Hotdogs (w/ franks + Ball Park Fran) separate from Hot Dog Buns and Hamburger Buns (Ball Park/BLPK HMBRGR)")

    # Burgers (beef patties / beef burgers) — not hash-brown patties
    assert 'BURGERS' in by_key, "Burgers missing"
    leftover_burg = [f for f in frequencies
                     if f['item_key'] in ('75/25 BEEF PATTIES', 'KRO BEEF BURGERS',
                                          '85% BEEF PATTY', 'BEEF PATTY')]
    assert not leftover_burg, f"beef patties/burgers should merge: {leftover_burg}"
    for raw in ("85% Beef Patty", "85% BEEF PATTY", "Beef Patty", "75/25 Beef Patties"):
        k, d = aggregate.human_name_key(raw)
        assert (k, d) == ("BURGERS", "Burgers"), f"{raw!r} expected BURGERS, got {(k, d)}"
    print(f"  PASS  Burgers: merged beef patties/burgers (incl 85% / singular), trips={by_key['BURGERS']['trip_count']}")

    # Hash brown patties across stores
    assert 'HASH BROWN PATTIES' in by_key, "Hash Brown Patties missing"
    leftover_hb = [f for f in frequencies
                   if f['item_key'] in ('KRO HASHBROWN PATTIE', 'HASH BROWN PATTIE')]
    assert not leftover_hb, f"hash brown aliases should merge: {leftover_hb}"
    assert by_key['HASH BROWN PATTIES']['item_key'] != 'BURGERS'
    print(f"  PASS  Hash Brown Patties separate from Burgers, trips={by_key['HASH BROWN PATTIES']['trip_count']}")

    # Bacon, Pepperoni, Whole Wheat Bread, Lasagna cross-store merges
    assert 'BACON' in by_key and by_key['BACON']['trip_count'] >= 2
    assert not [f for f in frequencies if f['item_key'] in ('THICK CUT BACON', 'KRO BACON')]
    assert 'PEPPERONI' in by_key
    assert not [f for f in frequencies if f['item_key'] in ('ORG THIN PEPPERONI', 'KRO PEPPERONI')]
    assert 'WHOLE WHEAT BREAD' in by_key
    assert '45 CAL WHEAT BREAD' in by_key, "45 Cal Wheat Bread must stay separate"
    assert 'LASAGNA' in by_key
    assert not [f for f in frequencies if f['item_key'] in ('LASAGNA 38OZ', 'KRO MEAT LASAGNA')]
    print("  PASS  Bacon / Pepperoni / Whole Wheat Bread / Lasagna merges; 45 Cal bread separate")

    # Pasta / Cheese Crackers / Tortillas merges (Charlie 2026-12-23)
    assert 'PASTA' in by_key, "Pasta missing"
    assert not [f for f in frequencies
                if f['item_key'] in ('BON ITALIA PASTA', 'LONG BRONZE PASTA')]
    assert 'CHEESE CRACKERS' in by_key
    assert not [f for f in frequencies if f['item_key'] == 'CHEEZIT CRACKERS']
    assert 'TORTILLAS' in by_key
    assert not [f for f in frequencies
                if f['item_key'] in ('FLOUR TORTILLAS', 'FAJITATORTILLA/20CT', 'MISSION WRAP')]
    print("  PASS  Pasta / Cheese Crackers / Tortillas merges")

    # Chili with Beans vs Skyline Chili — deliberately separate (no shared CHILI key)
    assert aggregate.human_name_key("Chili with Beans")[0] == "CHILI WITH BEANS"
    assert aggregate.human_name_key("Skyline Chili")[0] == "SKYLINE CHILI"
    assert 'CHILI' not in by_key, f"merged CHILI key should not exist: {by_key.get('CHILI')}"
    assert 'CHILI WITH BEANS' in by_key
    assert 'SKYLINE CHILI' in by_key
    print("  PASS  Chili with Beans vs Skyline Chili stay separate")

    # Canned Chicken (receipt prints KRO PRM CHK CHKN) separate from Chicken Breast
    assert aggregate.human_name_key("KRO PRM CHK CHKN") == ("CANNED CHICKEN", "Canned Chicken")
    assert aggregate.human_name_key("KRO PRM CHICKEN CHKN") == ("CANNED CHICKEN", "Canned Chicken")
    assert aggregate.human_name_key("Chicken Breast")[0] == "CHICKEN BREAST"
    # No leftover abbreviated key if present in frequencies
    assert not [f for f in frequencies
                if f['item_key'] in ('KRO PRM CHICKEN CHKN', 'KRO PRM CHK CHKN')]
    assert by_key.get('CHICKEN BREAST', {}).get('item_key') != 'CANNED CHICKEN'
    print("  PASS  Canned Chicken (KRO PRM CHK/CHICKEN CHKN) separate from Chicken Breast")

    # Deliberate separations + review fixes
    assert aggregate.human_name_key("PIZZA ROLLS")[0] != "FROZEN PIZZA"
    k, _ = aggregate.human_name_key("Pretzel Sticks/Mini")
    k2, _ = aggregate.human_name_key("PRETZEL PROTEIN SOFT PRETZEL SHARP ROLL")
    assert k != k2, "pretzel sticks must stay separate from soft protein pretzel roll"
    assert aggregate.human_name_key("45 Cal Wheat Bread")[0] != "WHOLE WHEAT BREAD"
    assert aggregate.human_name_key("FRANK'S REDHOT")[0] != "HOTDOGS"
    assert aggregate.human_name_key("FRANKS RED HOT SAUCE")[0] != "HOTDOGS"
    assert aggregate.human_name_key("BACON BITS")[0] != "BACON"
    assert aggregate.human_name_key("Turkey Bacon")[0] == "BACON"
    assert aggregate.human_name_key("HASH BROWN PATTY")[0] == "HASH BROWN PATTIES"
    assert aggregate.human_name_key("HASHBROWN PATTY")[0] == "HASH BROWN PATTIES"
    print("  PASS  deliberate separations + review fixes (pretzels, 45cal, redhot, bacon bits, hash singular)")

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
