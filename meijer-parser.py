#!/usr/bin/env python3
"""
Meijer receipt parser.

Follows the locked rules from audit.md / decisions.md and the Dec 6 2026
receipt format:

1. Stop parsing at TOTAL (or SUBTOTAL if TOTAL is missing) — footer, savings,
   and payment block never become items.
2. Item line starts with optional '*' (sale marker) + product code (8–14 digits)
   + name + paid price + optional F tax flag.
3. Identity = product code (like Aldi SKU). Same display name can have different
   codes and prices; name alone is not the key.
4. Multi-buy child lines under a parent merge into it:
     - `2 @ .65`          → qty=2, unit_price=0.65
     - `2 @ 2 / 8.00`     → qty=2, unit_price derived from line total
   Child lines never emit as separate items.
5. Sale / "was X now" lines are informational only. The paid price is the number
   on the item line; do not subtract the was-price and do not emit a separate item.
6. is_food defaults True when trailing flag is F or absent; False only for
   explicit non-food markers (not observed on the sample).
7. reconciles = abs(sum(line_totals) - printed TOTAL/SUBTOTAL) < 0.015

Returns a dict (same shape as Kroger) for easy integration with app / pipeline:
  {
    "items": [ {sku, name, qty, unit_price, line_total, is_food, tax_code}, ... ],
    "subtotal": float,          # sum of line_totals (merchandise)
    "printed_subtotal": float | None,
    "reconciles": bool,
  }
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


# Item line: optional leading *, then long product code, name, price, optional F
ITEM_RE = re.compile(
    r"^\*?\s*(\d{8,14})\s+(.+?)\s+([\d.]+)\s*([A-Za-z]?)\s*$"
)

# Multi-buy / qty child lines
#   "2 @ .65"
#   "2 @ 2 / 8.00"
#   "2@0.65"
CHILD_RE = re.compile(
    r"^\s*(\d+)\s*@\s*(?:(\d+)\s*/\s*)?([\d.]+)\s*$",
    re.IGNORECASE,
)

# "was 3.29 now" informational sale lines — ignore completely
WAS_RE = re.compile(
    r"^\s*(?:\d{8,14}\s+)?was\s+[\d.]+\s+now\s*$",
    re.IGNORECASE,
)

# Stop markers
TOTAL_RE = re.compile(r"^\s*TOTAL\s+([\d.]+)", re.IGNORECASE)
SUBTOTAL_RE = re.compile(r"^\s*SUBTOTAL\s+([\d.]+)", re.IGNORECASE)

# Explicit non-item footer / savings
DENY_RE = re.compile(
    r"(MEIJER\s+SAVINGS|SAVINGS\s+TOTAL|DEBIT|APPROVED|THANK\s+YOU|"
    r"CHANGE|BALANCE|TAX\s|NUMBER\s+OF\s+ITEMS|STORE\s*#)",
    re.IGNORECASE,
)


def parseMeijer(text: str) -> Dict[str, Any]:
    """
    Parse raw OCR / plain-text Meijer receipt into structured items.

    Returns dict with items, subtotal (sum of food+nonfood line totals),
    printed_subtotal, and reconciles boolean.
    """
    items: List[Dict[str, Any]] = []
    printed_total: Optional[float] = None
    printed_subtotal: Optional[float] = None
    current: Optional[Dict[str, Any]] = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # 1. Capture printed TOTAL / SUBTOTAL and stop item parsing at TOTAL
        m_tot = TOTAL_RE.match(line)
        if m_tot:
            printed_total = float(m_tot.group(1))
            break

        m_sub = SUBTOTAL_RE.match(line)
        if m_sub:
            printed_subtotal = float(m_sub.group(1))
            # Keep going in case TOTAL follows; do not break yet
            continue

        if DENY_RE.search(line):
            continue

        # Informational "was X now" — never an item
        if WAS_RE.match(line):
            continue

        # Child multi-buy line → merge into most recent parent
        m_child = CHILD_RE.match(line)
        if m_child and current is not None:
            qty = int(m_child.group(1))
            # group(2) is the "2" in "2 / 8.00" style; group(3) is the money token
            money = float(m_child.group(3))
            current["qty"] = qty
            # Prefer unit price from simple "N @ unit" form; for "N @ M / total"
            # derive unit from the already-recorded line_total.
            if m_child.group(2) is None:
                current["unit_price"] = money
            else:
                # "2 @ 2 / 8.00" — money is the package total; unit = line_total / qty
                if qty > 0 and current.get("line_total"):
                    current["unit_price"] = round(
                        float(current["line_total"]) / qty, 4
                    )
            continue

        # Item line
        m_item = ITEM_RE.match(line)
        if m_item:
            code = m_item.group(1)
            name = m_item.group(2).strip()
            line_total = float(m_item.group(3))
            flag = (m_item.group(4) or "").upper()

            # F = food (tax-exempt grocery); absence also treated as food on sample
            is_food = flag != "N"

            current = {
                "sku": code,
                "name": name,
                "qty": 1,
                "unit_price": line_total,  # default; overwritten by child if present
                "line_total": line_total,
                "is_food": is_food,
                "tax_code": flag or None,
            }
            items.append(current)
            continue

        # Anything else (header, date, etc.) ignored

    computed = round(sum(i["line_total"] for i in items), 2)
    target = printed_total if printed_total is not None else printed_subtotal
    reconciles = (
        target is not None and abs(computed - target) < 0.015
    )

    return {
        "items": items,
        "subtotal": computed,
        "printed_subtotal": printed_subtotal if printed_subtotal is not None else printed_total,
        "printed_total": printed_total,
        "reconciles": reconciles,
    }


# Alias used by app / pipeline
parse_receipt = parseMeijer


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sample = Path(__file__).with_name("Meijer 12.6.txt")
    if sample.exists():
        text = sample.read_text(encoding="utf-8")
    elif len(sys.argv) > 1:
        text = Path(sys.argv[1]).read_text(encoding="utf-8")
    else:
        print("Usage: python meijer-parser.py [receipt.txt]")
        sys.exit(1)

    r = parseMeijer(text)
    print(f"items={len(r['items'])}  subtotal={r['subtotal']:.2f}  "
          f"reconciles={r['reconciles']}")
    for it in r["items"]:
        print(
            f"  {it['sku']:<14} {it['name'][:28]:<28} "
            f"qty={it['qty']:>2}  unit={it['unit_price']:>6.2f}  "
            f"total={it['line_total']:>6.2f}  food={it['is_food']}"
        )
