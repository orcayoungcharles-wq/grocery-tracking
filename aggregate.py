"""
Aggregation layer for Aldi + Kroger + Meijer receipt items.

Pure functions only — no I/O, no UI.

Locked rules:
- Spending = merchandise subtotal of food items only (is_food == True).
- Tax, rounding, non-food excluded.
- Identity = human_name_key(name) for ALL stores (what a person would call it).
  Store is a statistics dimension, not part of the item key.
  SKU / product code is passthrough background only, never the grouping key.
- Frozen/pantry classification stores a confidence flag; never silently guess.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Union

# ---------------------------------------------------------------------------
# Token alias table (shared by human_name_key for all stores)
# Expand common abbreviations so identical products share a key.
# Phrase-level aliases in human_name_key() run FIRST (e.g. RTS RICE).
# ---------------------------------------------------------------------------

# Whole-token replacements (applied after uppercasing + whitespace collapse)
ALIAS_MAP: Dict[str, str] = {
    "HASHBRN": "HASHBROWN",
    "HASHBR": "HASHBROWN",
    "WW": "WHOLE WHEAT",
    "RT": "RTD",          # ready-to-drink / ready-to-
    "RTS": "READY TO SERVE",
    "CHK": "CHICKEN",
    "FR": "FRIED",
    "RCE": "RICE",
    "BRE": "BREAD",
    "BREPC": "BREAD",     # OCR glue of BRE + PC promo marker
    "BKRY": "BAKERY",
    "CHO": "CHOCOLATE",
    "CHIP": "CHIP",
    "CK": "COOKIE",
    "PRSL": "PRETZEL",
    "PRO": "PROTEIN",
    "SPSHRP": "SOFT PRETZEL SHARP",
    "RL": "ROLL",
    "STFR": "STOUFFER",
    "LASAGNA": "LASAGNA",
    "FRANKS": "FRANKS",
    "HOTDOG": "HOT DOG",
    "BUNS": "BUNS",
    "PEPPERONI": "PEPPERONI",
    "BACON": "BACON",
    "BURGERS": "BURGERS",
    "PATTIE": "PATTIE",
    "PATTIES": "PATTIES",
    "MEAT": "MEAT",
    "SQ": "SQUARE",
    "DR": "DR",           # brand prefix keep
    "SHAMPOO": "SHAMPOO",
    "BLPK": "BLPK",       # keep as-is (private-label brand token)
    "KRO": "KRO",         # keep as-is
    "BAR-S": "BAR-S",
    "PC": "",             # promo marker — drop if still present
}

# Tokens that should be dropped entirely after alias expansion
DROP_TOKENS = {"PC", ""}

# Non-food keyword filter (Kroger often omits the trailing N tax code on
# household items). Applied in normalize_item so spending stays food-only.
NON_FOOD_KEYWORDS = re.compile(
    r"\b(SHAMPOO|CONDITIONER|SOAP|DETERGENT|BLEACH|PAPER\s*BAG|"
    r"BAGS?|TOOTHPASTE|TOOTHBRUSH|DEODORANT|LOTION|TISSUE|NAPKIN|"
    r"PAPER\s*TOWEL|TRASH\s*BAG|CLEANER|DISH\s*SOAP)\b",
    re.IGNORECASE,
)


def _collapse_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def _title_key(key: str) -> str:
    """Title-case an uppercase item_key, preserving apostrophes (Campbell's)."""
    parts: List[str] = []
    for w in key.split():
        if "'" in w:
            head, tail = w.split("'", 1)
            parts.append(head.capitalize() + "'" + tail.lower())
        elif "-" in w and not w.startswith("-"):
            parts.append("-".join(p.capitalize() for p in w.split("-")))
        else:
            parts.append(w.capitalize())
    return " ".join(parts)


def human_name_key(name: str) -> tuple[str, str]:
    """
    Shared human-name identity for Aldi, Kroger, and Meijer.

    Returns (item_key, display_name) where item_key is the grouping key
    (uppercase normalized name) and display_name is its Title Case form.

    Steps:
      1. uppercase, collapse whitespace, strip trailing punctuation
      2. phrase aliases first (RTS RICE, HOT DOGS with size prefix, …)
      3. expand remaining tokens via ALIAS_MAP; drop PC/empty
    """
    cleaned = _collapse_ws(str(name or ""))
    upper = cleaned.upper()
    # strip trailing punctuation from whole string edges
    upper = upper.strip(".,;|")

    # --- Phrase aliases (run before token expansion) ---
    # Order matters: more specific forms (buns, hash-brown patties) before
    # broader ones (hotdogs/franks, burgers).

    # Hot dog buns stay their own group (not Hotdogs, not Hamburger Buns).
    # Covers "HOT DOG BUNS", "BLPK HOT DOG BUNS", brand-prefixed variants.
    if re.search(r"\bHOT\s*DOGS?\s+BUNS\b", upper):
        return "HOT DOG BUNS", "Hot Dog Buns"

    # Hamburger buns stay separate from hot dog buns.
    # HAMBURGER BUNS, BLPK HMBRGR BUNS, BALL PARK BUNS (Meijer hamburger buns).
    if (
        re.search(r"\bHAMBURGER\s+BUNS\b", upper)
        or re.search(r"\bHMBRGR\s+BUNS\b", upper)
        or re.search(r"\bBALL\s*PARK\s+BUNS\b", upper)
        or re.search(r"\bBLPK\s+HMBRGR\s+BUNS\b", upper)
    ):
        return "HAMBURGER BUNS", "Hamburger Buns"

    # Hotdogs / franks (not buns). Size prefix "12 OZ " stripped for match.
    # BAR-S FRANKS, UNCURED BEEF FRANK, BALL PARK FRAN, BLPK FRAN*, HOT DOG(S) → HOTDOGS.
    # Exclude hot sauce / FRANK'S REDHOT (name contains SAUCE or REDHOT).
    hotdog_body = re.sub(r"^\d+\s*OZ\.?\s+", "", upper)
    hotdog_body = re.sub(
        r"^(BAR-S|BAR\s+S|KRO|BLPK|BALL\s*PARK)\s+", "", hotdog_body
    )
    is_hot_sauce = bool(
        re.search(r"\bSAUCE\b", upper) or re.search(r"\bRED\s*HOT\b", upper)
    )
    if not is_hot_sauce and (
        re.fullmatch(r"HOT\s*DOGS?", hotdog_body)
        or re.search(r"\b(FRANKS?|FRAN|BEEF\s+FRANK)\b", upper)
        or re.search(r"\bBALL\s*PARK\s+FRANS?\b", upper)
        or re.search(r"\bBLPK\s+FRANS?\b", upper)
    ):
        return "HOTDOGS", "Hotdogs"

    # Microwave-rice pouch aliases (exact phrase only; not fried/cooked rice dishes)
    # RTS RICE / READY TO SERVE RICE / READY RICE -> MICROWAVE RICE
    if (
        re.search(r"\bRTS\s+RICE\b", upper)
        or re.search(r"\bREADY\s+TO\s+SERVE\s+RICE\b", upper)
        or re.search(r"\bREADY\s+RICE\b", upper)
    ):
        return "MICROWAVE RICE", "Microwave Rice"

    # Frozen pizza: any name containing PIZZA, unless it's rolls/sauce/crust/dough.
    # Explicit Aldi abbreviations that mean frozen pizza without the word "pizza".
    _FROZEN_PIZZA_ALIASES = {
        "RC CHS OR PEP",  # Aldi rising-crust cheese or pepperoni
    }
    if upper in _FROZEN_PIZZA_ALIASES:
        return "FROZEN PIZZA", "Frozen Pizza"
    if re.search(r"\bPIZZA\b", upper):
        if not re.search(r"\b(ROLLS?|SAUCE|CRUST|DOUGH)\b", upper):
            return "FROZEN PIZZA", "Frozen Pizza"

    # Hash brown patties (before general burgers/patties rule).
    # HASH BROWN / HASHBROWN / HASHBRN + PATTY/PATTIE/PATTIES → HASH BROWN PATTIES
    _hb_patty = r"PATT(?:Y|IES?)"
    if (
        re.search(rf"\bHASH\s*BROWN\s*{_hb_patty}\b", upper)
        or re.search(rf"\bHASHBROWN\s*{_hb_patty}\b", upper)
        or re.search(rf"\bHASHBRN\s*{_hb_patty}\b", upper)
    ):
        return "HASH BROWN PATTIES", "Hash Brown Patties"

    # Burgers / beef patties (not hash-brown patties).
    # 75/25 BEEF PATTIES, 85% BEEF PATTY, KRO BEEF BURGERS → BURGERS
    # PATTY / PATTIE / PATTIES all count (singular and plural spellings).
    if re.search(r"\bBEEF\s+PATT(?:Y|IES?)\b", upper) or re.search(
        r"\bBEEF\s+BURGERS?\b", upper
    ):
        return "BURGERS", "Burgers"
    if re.fullmatch(r"(KRO\s+)?BURGERS?", upper):
        return "BURGERS", "Burgers"

    # Bacon (style / brand prefix ignored). Turkey bacon joins; BACON BITS stays out.
    # THICK CUT BACON, KRO BACON, TURKEY BACON → BACON
    if re.search(r"\bBACON\b", upper) and not re.search(r"\bBITS?\b", upper):
        return "BACON", "Bacon"

    # Packaged pepperoni slices (not pizza that contains pepperoni — already handled).
    # ORG THIN PEPPERONI, KRO PEPPERONI → PEPPERONI
    if re.search(r"\bPEPPERONI\b", upper) and not re.search(r"\bPIZZA\b", upper):
        return "PEPPERONI", "Pepperoni"

    # 100% whole wheat bread (not 45-cal specialty loaves).
    # 100% WHEAT BREAD, KRO 100% WHOLE WHEAT RTD BREAD → WHOLE WHEAT BREAD
    if re.search(r"\b100\s*%\s*(WHOLE\s+)?WHEAT\b", upper) and re.search(
        r"\bBREAD\b", upper
    ):
        return "WHOLE WHEAT BREAD", "Whole Wheat Bread"

    # Frozen lasagna (size / "meat" qualifier ignored).
    # LASAGNA 38OZ, KRO MEAT LASAGNA → LASAGNA
    if re.search(r"\bLASAGNA\b", upper):
        return "LASAGNA", "Lasagna"

    # Pasta (any plain pasta line; shapes/brands still pasta on the list).
    # BON ITALIA PASTA, LONG BRONZE PASTA → PASTA
    if re.search(r"\bPASTA\b", upper):
        return "PASTA", "Pasta"

    # Cheese crackers (generic + Cheez-It brand).
    # CHEESE CRACKERS, CHEEZIT CRACKERS → CHEESE CRACKERS
    if re.search(r"\bCHEEZ\s*IT\b", upper) or re.search(r"\bCHEEZIT\b", upper):
        return "CHEESE CRACKERS", "Cheese Crackers"
    if re.search(r"\bCHEESE\s+CRACKERS?\b", upper):
        return "CHEESE CRACKERS", "Cheese Crackers"

    # Chili: deliberately NOT grouped — Chili with Beans and Skyline Chili
    # stay as separate human names (Charlie 2026-12-23 correction).

    # Canned chicken (Kroger "PRM CHK CHKN" / "PRM CHICKEN CHKN" / canned labels).
    # Separate from fresh Chicken Breast. CHK is the receipt abbreviation for chicken.
    if (
        re.search(r"\bPRM\s+(CHK|CHICKEN)\s+CHKN\b", upper)
        or re.search(r"\bCANNED\s+CHICKEN\b", upper)
    ):
        return "CANNED CHICKEN", "Canned Chicken"

    # Tortillas / wraps (flour, fajita, Mission wrap).
    # FLOUR TORTILLAS, FAJITATORTILLA, MISSION WRAP → TORTILLAS
    if (
        re.search(r"\bTORTILLAS?\b", upper)
        or re.search(r"\bFAJITA\s*TORTILLA", upper)
        or re.search(r"FAJITATORTILLA", upper)
        or re.search(r"\bWRAPS?\b", upper)
    ):
        return "TORTILLAS", "Tortillas"

    # Hard pretzel sticks / minis (not soft protein pretzel rolls).
    # PRETZEL STICKS/MINI → PRETZELS; soft protein roll left alone below.
    if re.search(r"\bPRETZEL\s+STICKS?\b", upper) or re.search(
        r"\bPRETZEL\s+STICKS?/?\s*MINI\b", upper
    ):
        return "PRETZELS", "Pretzels"
    if re.search(r"\bMINI\s+PRETZELS?\b", upper):
        return "PRETZELS", "Pretzels"

    # --- Token expansion ---
    tokens = upper.split()
    expanded: List[str] = []
    for tok in tokens:
        tok = tok.rstrip(".,;|")
        if not tok:
            continue
        # Do not expand RTS -> READY TO SERVE when it is part of rice phrase
        # (already handled above). Other RTS uses still expand.
        replacement = ALIAS_MAP.get(tok, tok)
        if replacement in DROP_TOKENS or replacement == "":
            continue
        expanded.extend(replacement.split())

    key = _collapse_ws(" ".join(expanded))
    display = _title_key(key) if key else cleaned
    return key, display


def _item_to_dict(item: Any) -> Dict[str, Any]:
    """Accept dataclass or plain dict."""
    if hasattr(item, "__dataclass_fields__"):
        return {
            "sku": getattr(item, "sku", None),
            "name": getattr(item, "name", None),
            "qty": getattr(item, "qty", 1),
            "line_total": float(getattr(item, "line_total", 0.0)),
            "is_food": bool(getattr(item, "is_food", True)),
            "tax_code": getattr(item, "tax_code", None),
            "unit_price": getattr(item, "unit_price", None),
        }
    return dict(item)


# ---------------------------------------------------------------------------
# 1. normalize_item
# ---------------------------------------------------------------------------

def normalize_item(item: Any, store: str) -> Dict[str, Any]:
    """
    Bridge Aldi / Kroger / Meijer item shapes into a common dict.

    Identity for ALL stores = human_name_key(name).
    SKU / product code is optional passthrough only (never the grouping key).
    Store is a statistics dimension, not part of item_key.

    Returns:
      {
        item_key: str,           # human name key, e.g. "FROZEN PIZZA"
        display_name: str,       # Title Case, e.g. "Frozen Pizza"
        store: str,              # "ALDI" | "KROGER" | "MEIJER"
        qty: int | float,
        line_total: float,
        is_food: bool,
        category_confidence: str | None,
        unsure: bool,
        sku: optional passthrough,
      }
    """
    store = store.upper().strip()
    d = _item_to_dict(item)

    qty = d.get("qty", 1) or 1
    line_total = float(d.get("line_total", 0.0))
    is_food = bool(d.get("is_food", True))
    name = str(d.get("name") or "").strip()

    if store == "ALDI":
        item_key, display_name = human_name_key(name)
        # Aldi tax code already sets is_food; keep parser value.
    elif store == "MEIJER":
        item_key, display_name = human_name_key(name)
        if NON_FOOD_KEYWORDS.search(name) or NON_FOOD_KEYWORDS.search(item_key):
            is_food = False
    elif store == "KROGER":
        item_key, display_name = human_name_key(name)
        # Keyword food filter: override when name is clearly non-food
        # (parser defaults is_food=True when the trailing tax code is absent).
        if NON_FOOD_KEYWORDS.search(name) or NON_FOOD_KEYWORDS.search(item_key):
            is_food = False
    else:
        raise ValueError(f"Unknown store: {store!r}")

    # Category confidence: parsers do not yet emit a category.
    # Default to None (unknown). Callers / future category layer can set
    # "high" / "low". We never invent a frozen/pantry label here.
    category_confidence = d.get("category_confidence")  # may be None

    unsure = bool(d.get("unsure", False))

    out = {
        "item_key": item_key,
        "display_name": display_name,
        "store": store,
        "qty": qty,
        "line_total": round(line_total, 2),
        "is_food": is_food,
        "category_confidence": category_confidence,
        "unsure": unsure,
    }
    # Optional passthrough fields for UI / datastore
    if d.get("sku") is not None:
        out["sku"] = d.get("sku")
    if d.get("unit_price") is not None:
        out["unit_price"] = d.get("unit_price")
    if d.get("tax_code") is not None:
        out["tax_code"] = d.get("tax_code")
    return out


# ---------------------------------------------------------------------------
# 2. merge_receipt
# ---------------------------------------------------------------------------

def merge_receipt(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Merge rows that share the same item_key *within one receipt*.

    Two KRO HASHBRN PATTIE lines → one row qty=2, total summed.
    Never merges across stores (caller must keep receipts separate).
    Preserves first-seen display_name and store.
    """
    if not items:
        return []

    buckets: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    for raw in items:
        # Accept either already-normalized dicts or raw parser items
        # (if store is present we treat as normalized; otherwise require
        # caller to have called normalize_item first).
        if "item_key" not in raw:
            raise ValueError(
                "merge_receipt expects normalized items "
                "(call normalize_item first)"
            )

        key = raw["item_key"]
        if key not in buckets:
            buckets[key] = {
                "item_key": key,
                "display_name": raw["display_name"],
                "store": raw["store"],
                "qty": 0,
                "line_total": 0.0,
                "is_food": raw.get("is_food", True),
                "category_confidence": raw.get("category_confidence"),
                "unsure": bool(raw.get("unsure", False)),
            }
            order.append(key)

        b = buckets[key]
        b["qty"] += raw.get("qty", 1) or 1
        b["line_total"] = round(b["line_total"] + float(raw.get("line_total", 0)), 2)
        # propagate unsure / low confidence if any row had it
        if raw.get("unsure"):
            b["unsure"] = True
        if raw.get("category_confidence") == "low":
            b["category_confidence"] = "low"

    return [buckets[k] for k in order]


# ---------------------------------------------------------------------------
# 3. monthly_summary
# ---------------------------------------------------------------------------

def _month_key(date_str: str) -> str:
    """Accept '2026-08-17' or '2026-08' → '2026-08'."""
    date_str = str(date_str).strip()
    if re.match(r"^\d{4}-\d{2}$", date_str):
        return date_str
    m = re.match(r"^(\d{4}-\d{2})", date_str)
    if m:
        return m.group(1)
    raise ValueError(f"Cannot extract YYYY-MM from date: {date_str!r}")


def monthly_summary(receipts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Aggregate a list of parsed receipts into per-month food spending.

    Each receipt dict must contain:
      {
        "date": "2026-08-17",          # or "2026-08"
        "store": "ALDI" | "KROGER",
        "items": [ ... parser items or already-normalized ... ],
        "unsure": [str, ...] optional  # from Kroger parse
      }

    Output:
      {
        "months": [
          {
            "month": "2026-08",
            "total_food_spend": float,
            "by_store": {"ALDI": x, "KROGER": y},
            "top_items": [
              {"item_key", "display_name", "qty", "total_spent"}, ...
            ],  # top 10 by total_spent
            "flagged": [ ... items with low confidence or unsure ... ]
          },
          ...
        ]
      }
    """
    # month → accumulator
    # items are tracked globally per month (across receipts) for top_items,
    # but we still process each receipt independently for merge.
    month_food: Dict[str, float] = defaultdict(float)
    month_by_store: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    # item_key → {display_name, qty, total_spent, store, ...}
    month_items: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    month_flagged: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for receipt in receipts:
        date = receipt["date"]
        store = receipt["store"].upper().strip()
        month = _month_key(date)
        raw_items = receipt.get("items") or []
        receipt_unsure = receipt.get("unsure") or []

        # Normalize every item, keep only food for spend totals
        normalized = [normalize_item(it, store) for it in raw_items]

        # Merge within this receipt only
        merged = merge_receipt(normalized)

        for it in merged:
            if not it.get("is_food", True):
                # still surface non-food in flagged if unsure, otherwise skip spend
                if it.get("unsure") or it.get("category_confidence") == "low":
                    month_flagged[month].append({
                        "item_key": it["item_key"],
                        "display_name": it["display_name"],
                        "store": store,
                        "qty": it["qty"],
                        "total_spent": it["line_total"],
                        "reason": "non-food or low-confidence",
                    })
                continue

            spend = float(it["line_total"])
            month_food[month] += spend
            month_by_store[month][store] += spend

            key = it["item_key"]
            # Cross-receipt accumulation for top_items (same key may appear
            # on multiple trips — we intentionally aggregate for ranking).
            # Deli Turkey on two different Aldi trips stays one bucket in
            # top_items; the test only requires they not be merged *inside*
            # a single receipt incorrectly, and that per-receipt merge works.
            if key not in month_items[month]:
                month_items[month][key] = {
                    "item_key": key,
                    "display_name": it["display_name"],
                    "qty": 0,
                    "total_spent": 0.0,
                    "store": store,
                }
            bucket = month_items[month][key]
            bucket["qty"] += it["qty"]
            bucket["total_spent"] = round(bucket["total_spent"] + spend, 2)

            # Flag low-confidence / unsure rows
            if it.get("category_confidence") == "low" or it.get("unsure"):
                month_flagged[month].append({
                    "item_key": key,
                    "display_name": it["display_name"],
                    "store": store,
                    "qty": it["qty"],
                    "total_spent": spend,
                    "reason": "low category confidence or parse unsure",
                })

        # Surface receipt-level unsure lines (Kroger)
        for u in receipt_unsure:
            month_flagged[month].append({
                "item_key": None,
                "display_name": str(u),
                "store": store,
                "qty": None,
                "total_spent": None,
                "reason": "parse unsure line",
            })

    # Build sorted output
    months_out: List[Dict[str, Any]] = []
    for month in sorted(month_food.keys()):
        items = list(month_items[month].values())
        items.sort(key=lambda x: (-x["total_spent"], x["item_key"]))
        top10 = [
            {
                "item_key": i["item_key"],
                "display_name": i["display_name"],
                "qty": i["qty"],
                "total_spent": round(i["total_spent"], 2),
            }
            for i in items[:10]
        ]

        by_store = {
            s: round(v, 2)
            for s, v in sorted(month_by_store[month].items())
        }

        months_out.append({
            "month": month,
            "total_food_spend": round(month_food[month], 2),
            "by_store": by_store,
            "top_items": top10,
            "flagged": month_flagged[month],
        })

    return {"months": months_out}
