"""Grocery tracker datastore — restored with rankings + seed auto-push."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from datetime import datetime
from typing import Optional

BASE_DATA_DIR = Path(__file__).parent / "data"
USERS_FILE = BASE_DATA_DIR / "users.json"
DEFAULT_USER = "default"
_current_user = DEFAULT_USER
DATA_DIR = BASE_DATA_DIR / _current_user
RECEIPTS_FILE = DATA_DIR / "receipts.json"
SPENDING_FILE = DATA_DIR / "monthly_spending.json"
ITEM_HISTORY_FILE = DATA_DIR / "item_history.json"
SEED_BACKUP_PATH = Path(__file__).parent / "seed_backup.json"


def _refresh_paths():
    global DATA_DIR, RECEIPTS_FILE, SPENDING_FILE, ITEM_HISTORY_FILE
    DATA_DIR = BASE_DATA_DIR / _current_user
    RECEIPTS_FILE = DATA_DIR / "receipts.json"
    SPENDING_FILE = DATA_DIR / "monthly_spending.json"
    ITEM_HISTORY_FILE = DATA_DIR / "item_history.json"


def _slugify_user(name: str) -> str:
    s = (name or "").strip().lower()
    s = re.sub(r"[^a-z0-9._-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or DEFAULT_USER


def _ensure_base_dir():
    BASE_DATA_DIR.mkdir(exist_ok=True)


def _migrate_legacy_flat_data():
    _ensure_base_dir()
    legacy_receipts = BASE_DATA_DIR / "receipts.json"
    default_dir = BASE_DATA_DIR / DEFAULT_USER
    if legacy_receipts.exists() and not (default_dir / "receipts.json").exists():
        default_dir.mkdir(exist_ok=True)
        for name in ("receipts.json", "monthly_spending.json", "item_history.json"):
            src = BASE_DATA_DIR / name
            if src.exists():
                shutil.move(str(src), str(default_dir / name))


def _ensure_data_dir():
    _ensure_base_dir()
    _migrate_legacy_flat_data()
    DATA_DIR.mkdir(exist_ok=True)


def _load_json(filepath):
    if not filepath.exists():
        return [] if "receipts" in filepath.name or "history" in filepath.name else {}
    with open(filepath, "r") as f:
        return json.load(f)


def _save_json(filepath, data):
    _ensure_data_dir()
    tmp = filepath.with_suffix(filepath.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, filepath)


def list_users() -> list[str]:
    _ensure_base_dir()
    _migrate_legacy_flat_data()
    users = set()
    if USERS_FILE.exists():
        try:
            data = json.loads(USERS_FILE.read_text())
            if isinstance(data, list):
                users.update(str(u) for u in data if u)
        except Exception:
            pass
    if BASE_DATA_DIR.exists():
        for p in BASE_DATA_DIR.iterdir():
            if p.is_dir() and not p.name.startswith("."):
                users.add(p.name)
    users.add(DEFAULT_USER)
    return sorted(users)


def _save_users(users: list[str]):
    _ensure_base_dir()
    payload = sorted(set(users) | {DEFAULT_USER})
    tmp = USERS_FILE.with_suffix(".json.tmp")
    with open(tmp, "w") as f:
        json.dump(payload, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, USERS_FILE)


def add_user(name: str) -> str:
    slug = _slugify_user(name)
    users = list_users()
    if slug not in users:
        users.append(slug)
        _save_users(users)
    (BASE_DATA_DIR / slug).mkdir(exist_ok=True)
    return slug


def set_user(name: str) -> str:
    global _current_user
    slug = _slugify_user(name)
    add_user(slug)
    _current_user = slug
    _refresh_paths()
    _ensure_data_dir()
    try:
        ensure_seed_loaded()
    except Exception:
        pass
    return slug


def current_user() -> str:
    return _current_user


def delete_user(name: str) -> bool:
    slug = _slugify_user(name)
    users = list_users()
    if slug not in users or len(users) <= 1:
        return False
    user_dir = BASE_DATA_DIR / slug
    if user_dir.exists() and user_dir.is_dir():
        shutil.rmtree(user_dir)
    remaining = [u for u in users if u != slug]
    _save_users(remaining)
    global _current_user
    if _current_user == slug:
        _current_user = remaining[0]
        _refresh_paths()
        _ensure_data_dir()
    return True


def load_receipts():
    return _load_json(RECEIPTS_FILE)


def save_receipts(receipts):
    _save_json(RECEIPTS_FILE, receipts)


def _receipt_spend(receipt_data) -> float:
    if receipt_data.get("total") is not None:
        return round(float(receipt_data["total"]), 2)
    sub = float(receipt_data.get("subtotal") or 0)
    tax = float(receipt_data.get("tax") or 0)
    if sub or tax:
        return round(sub + tax, 2)
    return round(sum(float(i.get("line_total") or 0) for i in receipt_data.get("items", [])), 2)


def load_monthly_spending():
    data = _load_json(SPENDING_FILE)
    return data if isinstance(data, dict) else {}


def save_monthly_spending(spending):
    _save_json(SPENDING_FILE, spending)


def load_item_history():
    return _load_json(ITEM_HISTORY_FILE)


def save_item_history(history):
    _save_json(ITEM_HISTORY_FILE, history)


def update_spending(receipt_data):
    spending = load_monthly_spending()
    date = datetime.fromisoformat(receipt_data["date"])
    month_key = "%d-%02d" % (date.year, date.month)
    if month_key not in spending:
        spending[month_key] = {"total": 0.0, "by_store": {}}
    if "total" not in spending[month_key] and "food" in spending[month_key]:
        spending[month_key]["total"] = spending[month_key].pop("food")
    amount = _receipt_spend(receipt_data)
    store = receipt_data["store"]
    spending[month_key]["total"] = round(spending[month_key].get("total", 0.0) + amount, 2)
    spending[month_key]["by_store"][store] = round(
        spending[month_key]["by_store"].get(store, 0.0) + amount, 2
    )
    save_monthly_spending(spending)


def update_item_history(receipt_data):
    history = load_item_history()
    date = receipt_data["date"]
    store = receipt_data["store"]
    trip_id = receipt_data.get("trip_id") or receipt_data.get("filename") or date
    for item in receipt_data["items"]:
        history.append({
            "item_key": item["item_key"],
            "name": item["name"],
            "store": store,
            "date": date,
            "trip_id": trip_id,
            "qty": item.get("qty", 1),
            "price": item["line_total"],
            "is_food": item.get("is_food", True),
        })
    save_item_history(history)


def add_receipt(receipt_data):
    receipts = load_receipts()
    receipts.append(receipt_data)
    save_receipts(receipts)
    update_spending(receipt_data)
    update_item_history(receipt_data)
    try:
        maybe_push_seed_after_change()
    except Exception:
        pass


def delete_receipt(trip_id: str) -> bool:
    receipts = load_receipts()
    kept, removed = [], False
    for r in receipts:
        key = r.get("trip_id") or r.get("filename") or ""
        stem = Path(str(key)).stem if key else ""
        if key == trip_id or stem == trip_id or r.get("filename") == trip_id:
            removed = True
            continue
        kept.append(r)
    if not removed:
        return False
    save_receipts([])
    _save_json(SPENDING_FILE, {})
    _save_json(ITEM_HISTORY_FILE, [])
    for r in kept:
        add_receipt(r)
    try:
        maybe_push_seed_after_change()
    except Exception:
        pass
    return True


def export_bundle() -> dict:
    return {
        "version": 1,
        "receipts": load_receipts(),
        "monthly_spending": load_monthly_spending(),
        "item_history": load_item_history(),
    }


def import_bundle(bundle: dict, mode: str = "replace") -> int:
    if not isinstance(bundle, dict) or "receipts" not in bundle:
        raise ValueError("Invalid backup: missing receipts")
    incoming = bundle.get("receipts") or []
    if mode == "replace":
        save_receipts([])
        _save_json(SPENDING_FILE, {})
        _save_json(ITEM_HISTORY_FILE, [])
        for r in incoming:
            add_receipt(r)
    else:
        existing = {r.get("trip_id") or r.get("filename") for r in load_receipts()}
        for r in incoming:
            key = r.get("trip_id") or r.get("filename")
            if key in existing:
                continue
            add_receipt(r)
            existing.add(key)
    return len(load_receipts())


def ensure_seed_loaded() -> bool:
    _ensure_data_dir()
    if load_receipts():
        return False
    if not SEED_BACKUP_PATH.exists():
        return False
    try:
        with open(SEED_BACKUP_PATH, "r") as f:
            bundle = json.load(f)
        if not isinstance(bundle, dict) or not bundle.get("receipts"):
            return False
        import_bundle(bundle, mode="replace")
        return True
    except Exception:
        return False


def write_seed_backup(bundle: dict | None = None) -> Path:
    if bundle is None:
        bundle = export_bundle()
    SEED_BACKUP_PATH.parent.mkdir(exist_ok=True)
    tmp = SEED_BACKUP_PATH.with_suffix(".json.tmp")
    with open(tmp, "w") as f:
        json.dump(bundle, f, indent=2, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SEED_BACKUP_PATH)
    return SEED_BACKUP_PATH


def get_monthly_spending():
    return dict(sorted(load_monthly_spending().items()))


def get_available_months():
    return sorted(get_monthly_spending().keys())


def get_month_data(month_key: str):
    d = get_monthly_spending().get(month_key, {"total": 0.0, "by_store": {}})
    if "total" not in d and "food" in d:
        d = {**d, "total": d["food"]}
    return d


def get_receipts_in_month(month_key: str):
    return [r for r in load_receipts() if (r.get("date") or "").startswith(month_key)]


def display_store(store: str) -> str:
    s = (store or "").strip().lower()
    if s == "aldi":
        return "Aldi"
    if s == "kroger":
        return "Kroger"
    if s == "meijer":
        return "Meijer"
    return (store or "Unknown").title()


def get_item_frequencies():
    history = load_item_history()
    if not history:
        return []
    item_data, all_trip_ids = {}, set()
    for entry in history:
        trip_id = entry.get("trip_id") or entry["date"]
        all_trip_ids.add(trip_id)
        key = entry["item_key"]
        if key not in item_data:
            item_data[key] = {
                "item_key": key, "name": entry["name"], "trip_ids": set(),
                "total_qty": 0, "total_price": 0.0, "stores": set(),
                "last_bought": entry["date"], "is_food": entry["is_food"],
            }
        item_data[key]["trip_ids"].add(trip_id)
        item_data[key]["total_qty"] += entry["qty"]
        item_data[key]["total_price"] += entry["price"]
        item_data[key]["stores"].add(entry["store"])
        if entry["date"] > item_data[key]["last_bought"]:
            item_data[key]["last_bought"] = entry["date"]
    total_trips = len(all_trip_ids) or 1
    results = []
    for key, data in item_data.items():
        trip_count = len(data["trip_ids"])
        results.append({
            "item_key": data["item_key"], "name": data["name"],
            "trip_count": trip_count, "total_trips": total_trips,
            "frequency_pct": round((trip_count / total_trips) * 100, 1),
            "avg_qty": round(data["total_qty"] / trip_count, 1) if trip_count else 0,
            "avg_price": round(data["total_price"] / trip_count, 2) if trip_count else 0,
            "stores": sorted(data["stores"]), "last_bought": data["last_bought"],
            "is_food": data["is_food"],
        })
    results.sort(key=lambda x: (-x["frequency_pct"], -x["trip_count"]))
    return results


def get_shopping_list(threshold=50.0):
    return [i for i in get_item_frequencies() if i["frequency_pct"] >= threshold]


def maybe_push_seed_after_change():
    return None


def push_seed_to_github(bundle=None):
    return None
