"""Fleet dashboard — every validated Grubhub store in the portfolio.

Runs a local HTTP server:
  GET /               -> HTML dashboard
  GET /api/refresh    -> JSON fleet snapshot (one entry per store, in parallel)

The Refresh button triggers live Grubhub API calls for every store at once
(ThreadPoolExecutor). Expect ~2-4 seconds end-to-end for 21 stores.

Usage:
    python dashboard.py
    # then open http://localhost:8765/
"""
import http.server
import json
import socketserver
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from http import HTTPStatus
from pathlib import Path

import requests

ROOT = Path(__file__).parent
PORT = 8765
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
CLIENT_ID = "beta_UmWlpstzQSFmocLy3h1UieYcVST"

# Load all 26 stores. 21 with gh_id get live Grubhub data; 5 without
# are marked pending (not on Grubhub — requires manual/merchant-portal check).
ALL_STORES = json.loads((ROOT / "stores.json").read_text(encoding="utf-8"))
LIVE_STORES = [s for s in ALL_STORES if s.get("gh_id")]
PENDING_STORES = [s for s in ALL_STORES if not s.get("gh_id")]


def _slugify_city(city):
    return city.strip().lower().replace(" ", "-")


def _slugify_addr(addr):
    # "146 South Main St." -> "146-s-main-st"
    s = addr.lower().strip()
    s = s.replace(".", "")
    s = (s.replace(" south ", " s ").replace(" north ", " n ")
           .replace(" east ", " e ").replace(" west ", " w "))
    return "-".join(s.split())


def _platform_links(store):
    """Compute DD (confirmed), Uber Eats city, Grubhub (restaurant or city),
    and Dunkin' locations URLs for the store card."""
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

# Token cache — refreshed on 401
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


def fetch_store(store):
    """Pull one store's live menu snapshot."""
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
    items_total = 0
    variants_total = 0
    items_unavailable = 0
    variants_unavailable = 0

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
                is_donut_group = (
                    "donut" in parent.lower()
                    and "munchkin" not in parent.lower()
                )
                for opt in cc.get("choice_option_list") or []:
                    variants_total += 1
                    opt_name = (opt.get("description")
                                or opt.get("name") or "?")
                    avail = bool(opt.get("available"))
                    if not avail:
                        variants_unavailable += 1
                        unavail_variants.append({
                            "parent": parent, "name": opt_name,
                        })
                    if is_donut_group:
                        k = opt_name.lower().strip()
                        if k not in donut_seen:
                            donut_seen.add(k)
                            donut_flavors.append({
                                "name": opt_name, "available": avail,
                            })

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


def pending_store_entry(store):
    """Non-Grubhub store — return shell with pending flag, no API call."""
    return _empty_store_shell(store)


def fetch_fleet():
    """Fetch all live stores in parallel; merge with pending stores."""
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

    pending_results = [pending_store_entry(s) for s in PENDING_STORES]
    results = live_results + pending_results
    results.sort(key=lambda r: r["pc"])

    live = [r for r in results if not r["pending"]]
    stores_total = len(results)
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
            "stores_total": stores_total,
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


# ---------------------------------------------------------------------------
# HTML

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Menu Monitor — 26 Locations</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,700;9..144,900&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<style>
  :root {
    --ink:#1a1410; --cream:#faf6ef; --pink:#ef4a8b; --pink-deep:#d63972;
    --orange:#ff6b35; --brown:#6b3410;
    --green:#2d7a3e; --red:#c0392b; --amber:#e8a83a; --gray:#8a8680;
    --line:rgba(26,20,16,0.12);
    --dd-red:#ff3008; --ue-green:#05a357; --gh-orange:#f15822; --dk-pink:#e91e63;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: 'JetBrains Mono', monospace;
    background: var(--cream); color: var(--ink);
    min-height: 100vh; padding: 32px;
    background-image:
      radial-gradient(circle at 20% 10%, rgba(239,74,139,.06) 0%, transparent 40%),
      radial-gradient(circle at 80% 80%, rgba(255,107,53,.05) 0%, transparent 40%);
  }
  .header {
    max-width: 1600px; margin: 0 auto 24px;
    display: flex; justify-content: space-between; align-items: flex-end;
    border-bottom: 3px solid var(--ink); padding-bottom: 24px;
    gap: 20px; flex-wrap: wrap;
  }
  .title-block h1 {
    font-family: 'Fraunces', serif; font-weight: 900; font-size: 56px;
    line-height: .95; letter-spacing: -.03em;
  }
  .title-block h1 .accent { color: var(--pink-deep); font-style: italic; }
  .subtitle {
    font-size: 11px; text-transform: uppercase; letter-spacing: .2em;
    margin-top: 12px; color: var(--brown);
  }
  .stats { display: flex; gap: 24px; text-align: right; flex-wrap: wrap; }
  .stat { border-left: 2px solid var(--line); padding-left: 14px; }
  .stat-value {
    font-family: 'Fraunces', serif; font-size: 36px; font-weight: 700;
    line-height: 1;
  }
  .stat-label {
    font-size: 10px; text-transform: uppercase; letter-spacing: .15em;
    color: var(--brown); margin-top: 6px;
  }
  .stat.ok .stat-value { color: var(--green); }
  .stat.warn .stat-value { color: var(--amber); }
  .stat.issues .stat-value { color: var(--red); }
  .stat.pending .stat-value { color: var(--orange); }
  .stat.closed .stat-value { color: var(--gray); }

  .controls {
    max-width: 1600px; margin: 0 auto 24px;
    display: flex; gap: 12px; flex-wrap: wrap; align-items: center;
  }
  .filter-btn {
    font-family: 'JetBrains Mono', monospace; font-size: 11px; font-weight: 500;
    text-transform: uppercase; letter-spacing: .1em;
    padding: 10px 18px; background: transparent;
    border: 2px solid var(--ink); color: var(--ink); cursor: pointer;
    transition: all .15s;
  }
  .filter-btn:hover { background: var(--ink); color: var(--cream); }
  .filter-btn.active { background: var(--pink-deep); border-color: var(--pink-deep); color: var(--cream); }
  .search {
    flex: 1; min-width: 200px;
    font-family: 'JetBrains Mono', monospace; font-size: 13px;
    padding: 10px 16px; background: transparent;
    border: 2px solid var(--ink); color: var(--ink);
  }
  .search:focus { outline: none; border-color: var(--pink-deep); }
  .refresh-btn {
    font-family: 'JetBrains Mono', monospace; font-size: 11px; font-weight: 700;
    text-transform: uppercase; letter-spacing: .1em;
    padding: 10px 18px; background: var(--pink-deep);
    border: 2px solid var(--pink-deep); color: var(--cream); cursor: pointer;
  }
  .refresh-btn:hover { background: var(--ink); border-color: var(--ink); }
  .refresh-btn:disabled { opacity: .6; cursor: wait; }
  .last-updated {
    font-size: 11px; color: var(--brown);
    text-transform: uppercase; letter-spacing: .1em;
  }
  .last-updated .dot {
    display: inline-block; width: 8px; height: 8px; border-radius: 50%;
    background: var(--green); margin-right: 6px; animation: pulse 2s infinite;
  }
  @keyframes pulse { 0%,100% { opacity: 1 } 50% { opacity: .4 } }

  .grid {
    max-width: 1600px; margin: 0 auto;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
    gap: 16px;
  }
  .store-card {
    background: #fff; border: 2px solid var(--ink);
    padding: 18px; position: relative;
    transition: transform .15s, box-shadow .15s;
    display: flex; flex-direction: column;
  }
  .store-card:hover { transform: translate(-2px,-2px); box-shadow: 4px 4px 0 var(--ink); }
  .store-card.critical { border-color: var(--red); border-width: 3px; }
  .store-card.warning  { border-color: var(--amber); }
  .store-card.pending  { border-color: var(--orange); border-style: dashed; }
  .store-card.closed   { opacity: .7; background: #f5f1ea; }

  .store-header {
    display: flex; justify-content: space-between; align-items: flex-start;
    margin-bottom: 12px; padding-bottom: 10px;
    border-bottom: 1px dashed var(--line); gap: 10px;
  }
  .store-id {
    font-size: 10px; color: var(--brown); letter-spacing: .1em;
    margin-bottom: 4px; font-weight: 700;
  }
  .store-name {
    font-family: 'Fraunces', serif; font-weight: 700; font-size: 17px;
    line-height: 1.2;
  }
  .store-address { font-size: 11px; color: var(--brown); margin-top: 4px; }

  .badges { display: flex; flex-direction: column; gap: 4px; align-items: flex-end; }
  .status-badge {
    font-size: 9px; font-weight: 700; text-transform: uppercase;
    letter-spacing: .1em; padding: 4px 8px; white-space: nowrap;
  }
  .status-badge.ok       { background: var(--green);  color: var(--cream); }
  .status-badge.warning  { background: var(--amber);  color: var(--ink); }
  .status-badge.critical { background: var(--red);    color: var(--cream); }
  .status-badge.pending  { background: var(--orange); color: var(--cream); }
  .open-badge {
    font-size: 9px; font-weight: 700; text-transform: uppercase;
    letter-spacing: .1em; padding: 3px 7px; white-space: nowrap;
    border: 1px solid;
  }
  .open-badge.open   { color: var(--green); border-color: var(--green); }
  .open-badge.closed { color: var(--gray);  border-color: var(--gray);  background: #eee; }
  .open-badge.err    { color: var(--amber); border-color: var(--amber); }

  .counts-line {
    font-size: 11px; color: var(--brown); margin-bottom: 10px;
    display: flex; gap: 12px; flex-wrap: wrap;
  }
  .counts-line b { color: var(--ink); font-weight: 700; }
  .counts-line .bad b { color: var(--red); }

  .platform-links {
    display: grid; grid-template-columns: repeat(4, 1fr);
    gap: 6px; margin-bottom: 10px;
  }
  .platform-link {
    font-size: 9px; font-weight: 700; text-transform: uppercase;
    letter-spacing: .08em; text-align: center; padding: 8px 4px;
    text-decoration: none; border: 1.5px solid currentColor;
    transition: all .1s; position: relative;
  }
  .platform-link:hover { color: var(--cream) !important; background: currentColor; }
  .platform-link.dd { color: var(--dd-red); }
  .platform-link.ue { color: var(--ue-green); }
  .platform-link.gh { color: var(--gh-orange); }
  .platform-link.dk { color: var(--dk-pink); }
  .platform-link.approximate::after {
    content: '~'; position: absolute; top: 2px; right: 4px;
    font-size: 10px; opacity: .6;
  }
  .open-all-btn {
    width: 100%;
    font-family: 'JetBrains Mono', monospace; font-size: 10px; font-weight: 700;
    text-transform: uppercase; letter-spacing: .1em;
    padding: 8px; background: var(--ink); color: var(--cream);
    border: none; cursor: pointer; margin-bottom: 12px;
  }
  .open-all-btn:hover { background: var(--pink-deep); }

  .dunkin-app-btn {
    display: block; width: 100%; text-align: center; text-decoration: none;
    font-family: 'JetBrains Mono', monospace;
    font-size: 12px; font-weight: 700; letter-spacing: .08em;
    text-transform: uppercase;
    padding: 12px 10px; margin-bottom: 10px;
    background: var(--dk-pink); color: var(--cream);
    border: 2px solid var(--dk-pink);
    transition: all .12s;
  }
  .dunkin-app-btn:hover,
  .dunkin-app-btn:active {
    background: var(--ink); border-color: var(--ink); color: var(--cream);
  }
  .dunkin-app-btn .hint {
    display: block; font-size: 9px; font-weight: 500;
    opacity: .85; margin-top: 2px; letter-spacing: .05em;
    text-transform: none;
  }

  .section-label {
    font-size: 9px; text-transform: uppercase; letter-spacing: .15em;
    color: var(--brown); font-weight: 700;
    margin: 10px 0 4px 0; padding-bottom: 2px;
    border-bottom: 1px dotted var(--line);
  }
  .chip-row { display: flex; flex-wrap: wrap; gap: 4px; margin: 4px 0 8px; }
  .chip {
    display: inline-block; padding: 3px 8px;
    font-size: 10px; font-weight: 500;
    border: 1px solid;
  }
  .chip.bad  { background: #fde4e1; color: var(--red);     border-color: var(--red); }
  .chip.warn { background: #fff3d6; color: #8a5d00;        border-color: var(--amber); }
  .chip.ok   { background: #dff3e1; color: var(--green);   border-color: var(--green); }
  .variant-group { margin-bottom: 4px; font-size: 10px; }
  .variant-group .parent {
    display: block; font-size: 9px; text-transform: uppercase;
    letter-spacing: .05em; color: var(--brown); font-weight: 700;
    margin-bottom: 2px;
  }
  .all-good {
    text-align: center; font-size: 10px; color: var(--green);
    padding: 8px 0; font-weight: 700;
    text-transform: uppercase; letter-spacing: .1em;
  }
  .pending-note {
    font-size: 11px; color: var(--brown); padding: 8px 0;
    border-top: 1px dashed var(--line); margin-top: 8px; line-height: 1.5;
  }
  .pending-note b { color: var(--orange); }

  /* Manual-entry form only shown for pending stores */
  .entry-form {
    border-top: 1px dashed var(--line); padding-top: 10px; margin-top: auto;
  }
  .entry-form input[type="text"] {
    width: 100%; font-family: 'JetBrains Mono', monospace;
    font-size: 11px; padding: 6px 8px;
    border: 1px solid var(--line); background: transparent;
    margin-bottom: 6px;
  }
  .entry-form input[type="text"]:focus { outline: none; border-color: var(--pink-deep); }
  .entry-row { display: flex; gap: 6px; }
  .type-select {
    flex: 1; font-family: 'JetBrains Mono', monospace;
    font-size: 10px; padding: 6px;
    border: 1px solid var(--line); background: transparent;
  }
  .add-btn {
    font-family: 'JetBrains Mono', monospace; font-size: 10px; font-weight: 700;
    text-transform: uppercase; letter-spacing: .1em;
    padding: 6px 12px; background: var(--pink-deep); color: var(--cream);
    border: none; cursor: pointer;
  }
  .add-btn:hover { background: var(--ink); }
  .manual-list { list-style: none; font-size: 11px; margin-top: 8px; }
  .manual-list li {
    display: flex; justify-content: space-between; align-items: center;
    padding: 4px 0; border-bottom: 1px dotted var(--line);
  }
  .remove-btn {
    background: transparent; border: none; color: var(--brown);
    cursor: pointer; font-size: 14px; padding: 0 4px; opacity: .5;
  }
  .remove-btn:hover { opacity: 1; color: var(--red); }

  .error-msg { font-size: 11px; color: var(--red); margin-bottom: 8px; }

  .legend {
    max-width: 1600px; margin: 32px auto 0;
    padding: 16px 20px; background: rgba(26,20,16,.03);
    border: 1px dashed var(--line);
    display: flex; gap: 28px; flex-wrap: wrap; font-size: 11px;
  }
  .legend-item { display: flex; align-items: center; gap: 8px; }
  .legend-dot { width: 10px; height: 10px; flex-shrink: 0; }

  @media (max-width: 640px) {
    body { padding: 16px; }
    .title-block h1 { font-size: 40px; }
    .stat-value { font-size: 28px; }
    .stats { gap: 14px; }
    .grid { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>

<header class="header">
  <div class="title-block">
    <h1>Menu <span class="accent">Monitor</span></h1>
    <div class="subtitle">26 Locations · Live Grubhub availability</div>
  </div>
  <div class="stats">
    <div class="stat ok"><div class="stat-value" id="stat-ok">–</div><div class="stat-label">All Good</div></div>
    <div class="stat warn"><div class="stat-value" id="stat-warning">–</div><div class="stat-label">Minor</div></div>
    <div class="stat issues"><div class="stat-value" id="stat-critical">–</div><div class="stat-label">Needs Action</div></div>
    <div class="stat closed"><div class="stat-value" id="stat-closed">–</div><div class="stat-label">Closed</div></div>
    <div class="stat pending"><div class="stat-value" id="stat-pending">–</div><div class="stat-label">Pending</div></div>
  </div>
</header>

<div class="controls">
  <button class="filter-btn active" data-filter="all">All</button>
  <button class="filter-btn" data-filter="open">Open now</button>
  <button class="filter-btn" data-filter="critical">Needs Action</button>
  <button class="filter-btn" data-filter="warning">Minor</button>
  <button class="filter-btn" data-filter="ok">All Good</button>
  <button class="filter-btn" data-filter="closed">Closed</button>
  <button class="filter-btn" data-filter="pending">Pending</button>
  <input type="text" class="search" placeholder="Search by address, city, or PC..." id="search">
  <button class="refresh-btn" id="refresh-btn">↻ Refresh</button>
  <div class="last-updated"><span class="dot"></span><span id="update-time">Loading…</span></div>
</div>

<div class="grid" id="grid"></div>

<div class="legend">
  <div class="legend-item"><span class="legend-dot" style="background:var(--red)"></span><span>Auto-detected unavailable on Grubhub</span></div>
  <div class="legend-item"><span class="legend-dot" style="background:var(--orange)"></span><span>Pending — not on Grubhub, use merchant portal</span></div>
  <div class="legend-item"><span style="color:var(--dd-red); font-weight:700;">DD</span><span>DoorDash</span></div>
  <div class="legend-item"><span style="color:var(--ue-green); font-weight:700;">UE</span><span>Uber Eats</span></div>
  <div class="legend-item"><span style="color:var(--gh-orange); font-weight:700;">GH</span><span>Grubhub</span></div>
  <div class="legend-item"><span style="color:var(--dk-pink); font-weight:700;">DK</span><span>Dunkin' locations</span></div>
  <div class="legend-item"><span><b>~</b> = city-level fallback URL</span></div>
</div>

<script>
const $ = s => document.querySelector(s);
const $$ = s => document.querySelectorAll(s);
const refreshBtn = $("#refresh-btn");

// Manual-entry state lives in localStorage keyed by PC; only used for pending stores.
const MANUAL_KEY = "menu-monitor-manual-v1";
let manualState = {};
try { manualState = JSON.parse(localStorage.getItem(MANUAL_KEY) || "{}"); } catch(e) { manualState = {}; }
function saveManual() { localStorage.setItem(MANUAL_KEY, JSON.stringify(manualState)); }
function manualFor(pc) { return manualState[pc] || []; }

let LAST = null;
let currentFilter = "all";
let currentSearch = "";

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g,
    m => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[m]));
}

// Severity: combines Grubhub data + user-entered manual flags (pending stores)
function severity(s) {
  if (s.pending) {
    const manual = manualFor(s.pc);
    const appOnly = manual.filter(m => m.type === "app-only").length;
    const both = manual.filter(m => m.type === "both").length;
    if (appOnly + both === 0) return "pending";
    if (appOnly >= 2 || both >= 2) return "critical";
    return "warning";
  }
  if (s.error) return "warning";
  const c = s.counts;
  if (c.items_unavailable >= 2 || c.variants_unavailable >= 6) return "critical";
  if (c.items_unavailable >= 1 || c.variants_unavailable >= 1) return "warning";
  return "ok";
}

function badgeForSeverity(sev) {
  const text = {ok:"All Good", warning:"Minor", critical:"Action Needed", pending:"Pending"}[sev] || "";
  return `<span class="status-badge ${sev}">${text}</span>`;
}

function openBadge(s) {
  if (s.pending) return "";
  if (s.error)               return `<span class="open-badge err">Err</span>`;
  if (s.open_now === true)   return `<span class="open-badge open">Open</span>`;
  if (s.open_now === false)  return `<span class="open-badge closed">Closed</span>`;
  return "";
}

function platformLinks(s) {
  const ddApprox = s.dd_exact ? "" : "approximate";
  const ghApprox = s.gh_exact ? "" : "approximate";
  const ddTitle = s.dd_exact ? "DoorDash store page" : "DoorDash city list (pick your store)";
  const ghTitle = s.gh_exact ? "Grubhub store page (live data source)" : "Grubhub city list (store not on platform)";
  return `
    <a class="dunkin-app-btn" href="${esc(s.dk_url)}" target="_blank" rel="noopener"
       title="On iPhone: opens the Dunkin' app to this store (Universal Link). On desktop: opens locations page.">
      📱 Open in Dunkin' App
      <span class="hint">Tap on iPhone · opens this store in the app</span>
    </a>
    <div class="platform-links">
      <a class="platform-link dd ${ddApprox}" href="${esc(s.dd_url)}" target="_blank" title="${ddTitle}">DD</a>
      <a class="platform-link ue approximate" href="${esc(s.ue_url)}" target="_blank" title="Uber Eats city list">UE</a>
      <a class="platform-link gh ${ghApprox}" href="${esc(s.gh_url)}" target="_blank" title="${ghTitle}">GH</a>
      <a class="platform-link dk" href="${esc(s.dk_url)}" target="_blank" title="Dunkin' locations">DK</a>
    </div>
    <button class="open-all-btn" data-open-all="${esc(s.pc)}">↗ Open all 4 in new tabs</button>`;
}

function liveSection(s) {
  const c = s.counts;
  const itemsHTML = s.unavail_items.length
    ? `<div class="chip-row">${s.unavail_items.map(x => `<span class="chip bad">${esc(x.name)}</span>`).join("")}</div>`
    : `<div class="all-good">All items available</div>`;
  let varsHTML;
  if (s.unavail_variants.length) {
    const byParent = {};
    for (const v of s.unavail_variants) (byParent[v.parent] ??= []).push(v.name);
    varsHTML = Object.entries(byParent).map(([p, names]) =>
      `<div class="variant-group"><span class="parent">${esc(p)}</span>` +
      `<div class="chip-row">${names.map(n => `<span class="chip warn">${esc(n)}</span>`).join("")}</div></div>`
    ).join("");
  } else {
    varsHTML = `<div class="all-good">Every variant available</div>`;
  }
  const donutsHTML = s.donut_flavors.length
    ? `<div class="chip-row">${s.donut_flavors.map(d =>
        `<span class="chip ${d.available ? "ok" : "bad"}">${esc(d.name)}</span>`).join("")}</div>`
    : "";

  const errHTML = s.error ? `<div class="error-msg">fetch error: ${esc(s.error)}</div>` : "";
  return `
    ${errHTML}
    <div class="counts-line">
      <span><b>${c.items_total}</b> items</span>
      <span class="${c.items_unavailable?'bad':''}"><b>${c.items_unavailable}</b> unavail</span>
      <span><b>${c.variants_total}</b> variants</span>
      <span class="${c.variants_unavailable?'bad':''}"><b>${c.variants_unavailable}</b> unavail</span>
    </div>
    <div class="section-label">Unavailable items</div>
    ${itemsHTML}
    <div class="section-label">Unavailable variants</div>
    ${varsHTML}
    ${donutsHTML ? `<div class="section-label">Donut flavors</div>${donutsHTML}` : ""}
  `;
}

function pendingSection(s) {
  const manual = manualFor(s.pc);
  const listHTML = manual.length
    ? `<ul class="manual-list">${manual.map((m, i) => `
        <li>
          <span><span class="chip ${m.type === "app-only" ? "bad" : "warn"}">${m.type}</span>
            ${esc(m.item)}</span>
          <button class="remove-btn" data-rm="${esc(s.pc)}:${i}" title="Clear">✕</button>
        </li>`).join("")}</ul>`
    : "";
  return `
    <div class="pending-note">
      <b>Pending Grubhub.</b> ${esc(s.pending_reason || "Not on Grubhub — use merchant portal or manual entry.")}
    </div>
    <div class="entry-form">
      <input type="text" placeholder="Add unavailable item..." id="input-${esc(s.pc)}" data-input-for="${esc(s.pc)}">
      <div class="entry-row">
        <select class="type-select" id="type-${esc(s.pc)}">
          <option value="app-only">App Only</option>
          <option value="both">Both (App + POS)</option>
        </select>
        <button class="add-btn" data-add="${esc(s.pc)}">Add</button>
      </div>
      ${listHTML}
    </div>`;
}

function storeCard(s) {
  const sev = severity(s);
  const classes = ["store-card", sev];
  if (!s.pending && s.open_now === false) classes.push("closed");

  const body = s.pending ? pendingSection(s) : liveSection(s);

  return `
    <div class="${classes.join(" ")}"
         data-sev="${sev}"
         data-open="${(!s.pending && s.open_now === true) ? 1 : 0}"
         data-closed="${(!s.pending && s.open_now === false) ? 1 : 0}"
         data-pending="${s.pending ? 1 : 0}"
         data-search="${esc((s.pc + " " + s.city + " " + s.address).toLowerCase())}">
      <div class="store-header">
        <div>
          <div class="store-id">PC ${esc(s.pc)}${s.gh_id ? " · GH " + esc(s.gh_id) : ""}</div>
          <div class="store-name">${esc(s.city)}</div>
          <div class="store-address">${esc(s.address)}${s.zip ? ", " + esc(s.zip) : ""}</div>
        </div>
        <div class="badges">
          ${badgeForSeverity(sev)}
          ${openBadge(s)}
        </div>
      </div>
      ${platformLinks(s)}
      ${body}
    </div>`;
}

function renderStats() {
  if (!LAST) return;
  const counts = { ok:0, warning:0, critical:0, closed:0, pending:0 };
  for (const s of LAST.stores) {
    if (s.pending) { counts.pending++; continue; }
    if (!s.pending && s.open_now === false) counts.closed++;
    const sev = severity(s);
    counts[sev] = (counts[sev] || 0) + 1;
  }
  $("#stat-ok").textContent       = counts.ok;
  $("#stat-warning").textContent  = counts.warning;
  $("#stat-critical").textContent = counts.critical;
  $("#stat-closed").textContent   = counts.closed;
  $("#stat-pending").textContent  = counts.pending;
}

function render() {
  if (!LAST) return;
  $("#grid").innerHTML = LAST.stores.map(storeCard).join("");
  renderStats();
  applyFilters();
}

function applyFilters() {
  const q = currentSearch.toLowerCase();
  $$(".store-card").forEach(el => {
    let show = true;
    if (currentFilter !== "all") {
      const sev = el.dataset.sev;
      if (currentFilter === "open") { if (el.dataset.open !== "1") show = false; }
      else if (currentFilter === "closed") { if (el.dataset.closed !== "1") show = false; }
      else if (currentFilter === "pending") { if (el.dataset.pending !== "1") show = false; }
      else if (sev !== currentFilter) show = false;
    }
    if (q && !el.dataset.search.includes(q)) show = false;
    el.style.display = show ? "" : "none";
  });
}

async function refresh() {
  refreshBtn.disabled = true; refreshBtn.textContent = "Fetching…";
  $("#update-time").textContent = "Fetching…";
  try {
    const r = await fetch("/api/refresh", {cache: "no-store"});
    const d = await r.json();
    if (d.error) throw new Error(d.error);
    LAST = d;
    const when = new Date(d.fetched_at);
    const hh = when.getHours(), mm = String(when.getMinutes()).padStart(2,"0");
    const ampm = hh >= 12 ? "PM" : "AM";
    const h12 = hh % 12 || 12;
    $("#update-time").textContent = `Updated ${h12}:${mm} ${ampm} · ${d.elapsed_sec}s`;
    render();
  } catch (e) {
    $("#update-time").textContent = "Error — " + String(e);
    $("#grid").innerHTML = `<div style="grid-column:1/-1;padding:24px;color:var(--red);font-size:13px;">
      Refresh failed: ${esc(String(e))}</div>`;
  } finally {
    refreshBtn.disabled = false; refreshBtn.textContent = "↻ Refresh";
  }
}

// ---- event delegation (grid re-renders so we delegate from body) ----
document.body.addEventListener("click", e => {
  const add = e.target.closest("[data-add]");
  if (add) {
    const pc = add.dataset.add;
    const input = document.querySelector(`[data-input-for="${CSS.escape(pc)}"]`);
    const typeSel = document.getElementById(`type-${pc}`);
    const v = (input?.value || "").trim();
    if (!v) return;
    (manualState[pc] ??= []).push({ item: v, type: typeSel.value });
    saveManual();
    render();
    return;
  }
  const rm = e.target.closest("[data-rm]");
  if (rm) {
    const [pc, idx] = rm.dataset.rm.split(":");
    if (manualState[pc]) {
      manualState[pc].splice(+idx, 1);
      if (manualState[pc].length === 0) delete manualState[pc];
      saveManual();
      render();
    }
    return;
  }
  const openAll = e.target.closest("[data-open-all]");
  if (openAll) {
    const pc = openAll.dataset.openAll;
    const s = LAST?.stores.find(x => x.pc === pc);
    if (!s) return;
    [s.dd_url, s.ue_url, s.gh_url, s.dk_url].filter(Boolean).forEach((u, i) =>
      setTimeout(() => window.open(u, "_blank"), i * 80));
    return;
  }
});

document.body.addEventListener("keypress", e => {
  if (e.key !== "Enter") return;
  const input = e.target.closest("[data-input-for]");
  if (!input) return;
  const pc = input.dataset.inputFor;
  document.querySelector(`[data-add="${CSS.escape(pc)}"]`)?.click();
});

$$(".filter-btn").forEach(b => b.addEventListener("click", () => {
  $$(".filter-btn").forEach(x => x.classList.remove("active"));
  b.classList.add("active");
  currentFilter = b.dataset.filter;
  applyFilters();
}));

$("#search").addEventListener("input", e => {
  currentSearch = e.target.value;
  applyFilters();
});

refreshBtn.addEventListener("click", refresh);
refresh();
</script>

</body>
</html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(HTTPStatus.OK, DASHBOARD_HTML.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        if self.path.startswith("/api/refresh"):
            try:
                snap = fetch_fleet()
                body = json.dumps(snap).encode("utf-8")
                self._send(HTTPStatus.OK, body, "application/json")
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode("utf-8")
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, body,
                           "application/json")
            return
        self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

    def log_message(self, fmt, *args):
        print(f"  [{self.log_date_time_string()}] {fmt % args}")


def main():
    print(f"Menu Monitor — Grubhub-backed fleet dashboard")
    print(f"  live (Grubhub API): {len(LIVE_STORES)} stores")
    print(f"  pending (manual):   {len(PENDING_STORES)} stores")
    print(f"  total:              {len(ALL_STORES)} stores")
    print(f"  open:               http://localhost:{PORT}/")
    print()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", PORT), Handler) as srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print("\nshutting down")


if __name__ == "__main__":
    main()
