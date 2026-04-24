"""Vercel serverless endpoint — GET /api/refresh.

Pulls live menu availability from Grubhub for every validated store and
merges in the 5 pending stores (no gh_id) as manual-check placeholders.
Reads stores.json from the deployment root.
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
CLIENT_ID = "beta_UmWlpstzQSFmocLy3h1UieYcVST"

# Deployment root = parent of this file's parent (api/refresh.py -> repo root)
ROOT = Path(__file__).resolve().parent.parent
ALL_STORES = json.loads((ROOT / "stores.json").read_text(encoding="utf-8"))
LIVE_STORES = [s for s in ALL_STORES if s.get("gh_id")]
PENDING_STORES = [s for s in ALL_STORES if not s.get("gh_id")]


def _slugify_city(city):
    return city.strip().lower().replace(" ", "-")


def _slugify_addr(addr):
    s = addr.lower().strip().replace(".", "")
    s = (s.replace(" south ", " s ").replace(" north ", " n ")
           .replace(" east ", " e ").replace(" west ", " w "))
    return "-".join(s.split())


def _platform_links(store):
    city_slug = _slugify_city(store["city"])
    gh_id = store.get("gh_id")
    return {
        "dd_url":   store.get("dd") or f"https://www.doordash.com/city/{city_slug}-ma/b/dunkin'-436529/",
        "dd_exact": bool(store.get("dd")),
        "ue_url":   f"https://www.ubereats.com/brand-city/{city_slug}-ma/dunkin-donuts",
        "gh_url":   (f"https://www.grubhub.com/restaurant/dunkin/{gh_id}"
                     if gh_id else
                     f"https://www.grubhub.com/food/dunkin/ma-{city_slug}"),
        "gh_exact": bool(gh_id),
        "dk_url":   (f"https://locations.dunkindonuts.com/en/ma/{city_slug}/"
                     f"{_slugify_addr(store['address'])}/{store['pc']}"),
    }


_token = {"value": None, "ts": 0}
_tok_lock = threading.Lock()


def auth():
    r = requests.post(
        "https://api-gtm.grubhub.com/auth",
        json={"brand": "GRUBHUB", "client_id": CLIENT_ID,
              "device_id": "dashboard", "scope": "anonymous"},
        headers={"User-Agent": UA, "Accept": "application/json"},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()["session_handle"]["access_token"]


def get_token(force=False):
    with _tok_lock:
        if force or not _token["value"] or time.time() - _token["ts"] > 1500:
            _token["value"] = auth()
            _token["ts"] = time.time()
        return _token["value"]


def _request_restaurant(gh_id, token):
    url = (f"https://api-gtm.grubhub.com/restaurants/{gh_id}"
           f"?hideUnavailable=false&hideChoiceCategories=false"
           f"&version=4&orderType=standard")
    h = {"User-Agent": UA, "Authorization": f"Bearer {token}",
         "Accept": "application/json"}
    return requests.get(url, headers=h, timeout=25)


def _empty_store_shell(store):
    links = _platform_links(store)
    return {
        "pc": store["pc"],
        "address": store["address"],
        "city": store["city"],
        "zip": store.get("zip", ""),
        "gh_id": store.get("gh_id"),
        "pending": not bool(store.get("gh_id")),
        "pending_reason": store.get("gh_reject_reason"),
        "open_now": None,
        "error": None,
        "counts": {"items_total": 0, "items_unavailable": 0,
                   "variants_total": 0, "variants_unavailable": 0},
        "unavail_items": [],
        "unavail_variants": [],
        "donut_flavors": [],
        **links,
    }


def fetch_store(store):
    try:
        tok = get_token()
        r = _request_restaurant(store["gh_id"], tok)
        if r.status_code == 401:
            tok = get_token(force=True)
            r = _request_restaurant(store["gh_id"], tok)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        shell = _empty_store_shell(store)
        shell["error"] = str(e)
        return shell

    rest = data.get("restaurant") or {}
    open_now = (data.get("restaurant_availability") or {}).get("open")

    unavail_items = []
    unavail_variants = []
    donut_flavors = []
    donut_seen = set()
    items_total = variants_total = 0
    items_unavailable = variants_unavailable = 0

    for cat in rest.get("menu_category_list") or []:
        cat_name = cat.get("name") or ""
        for it in cat.get("menu_item_list") or []:
            items_total += 1
            item_name = it.get("name") or it.get("description") or "?"
            if not it.get("available"):
                items_unavailable += 1
                unavail_items.append({"name": item_name, "category": cat_name})
            for cc in it.get("choice_category_list") or []:
                cc_name = cc.get("name") or cc.get("description") or ""
                parent = f"{item_name} / {cc_name}"
                is_donut_group = ("donut" in parent.lower()
                                  and "munchkin" not in parent.lower())
                for opt in cc.get("choice_option_list") or []:
                    variants_total += 1
                    opt_name = opt.get("description") or opt.get("name") or "?"
                    avail = bool(opt.get("available"))
                    if not avail:
                        variants_unavailable += 1
                        unavail_variants.append({"parent": parent, "name": opt_name})
                    if is_donut_group:
                        k = opt_name.lower().strip()
                        if k not in donut_seen:
                            donut_seen.add(k)
                            donut_flavors.append({"name": opt_name, "available": avail})

    result = _empty_store_shell(store)
    result["open_now"] = open_now
    result["counts"] = {
        "items_total": items_total,
        "items_unavailable": items_unavailable,
        "variants_total": variants_total,
        "variants_unavailable": variants_unavailable,
    }
    result["unavail_items"] = unavail_items
    result["unavail_variants"] = unavail_variants
    result["donut_flavors"] = donut_flavors
    return result


def fetch_fleet():
    start = time.time()
    live_results = [None] * len(LIVE_STORES)
    with ThreadPoolExecutor(max_workers=12) as pool:
        fut_to_idx = {pool.submit(fetch_store, s): i
                      for i, s in enumerate(LIVE_STORES)}
        for fut in as_completed(fut_to_idx):
            idx = fut_to_idx[fut]
            try:
                live_results[idx] = fut.result()
            except Exception as e:
                shell = _empty_store_shell(LIVE_STORES[idx])
                shell["error"] = str(e)
                live_results[idx] = shell

    pending_results = [_empty_store_shell(s) for s in PENDING_STORES]
    results = live_results + pending_results
    results.sort(key=lambda r: r["pc"])

    live = [r for r in results if not r["pending"]]
    stores_open = sum(1 for r in live if r["open_now"] is True)
    stores_closed = sum(1 for r in live if r["open_now"] is False)
    stores_err = sum(1 for r in live if r["error"])
    stores_pending = sum(1 for r in results if r["pending"])
    items_unavail_total = sum(r["counts"]["items_unavailable"] for r in live)
    variants_unavail_total = sum(r["counts"]["variants_unavailable"] for r in live)
    stores_with_issues = sum(
        1 for r in live
        if r["counts"]["items_unavailable"] or r["counts"]["variants_unavailable"]
    )
    elapsed = round(time.time() - start, 2)

    return {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": elapsed,
        "fleet": {
            "stores_total": len(results),
            "stores_open": stores_open,
            "stores_closed": stores_closed,
            "stores_err": stores_err,
            "stores_pending": stores_pending,
            "stores_with_issues": stores_with_issues,
            "items_unavailable": items_unavail_total,
            "variants_unavailable": variants_unavail_total,
        },
        "stores": results,
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            snap = fetch_fleet()
            body = json.dumps(snap).encode("utf-8")
            code = 200
        except Exception as e:
            body = json.dumps({"error": str(e)}).encode("utf-8")
            code = 500
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
