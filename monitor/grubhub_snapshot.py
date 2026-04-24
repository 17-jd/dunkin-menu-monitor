"""Take a Grubhub availability snapshot of every live store.

Runs in seconds via Grubhub's public API (no browser, no paid service).
Writes one JSON file per store to monitor/gh_snapshots/.

Snapshot shape (flat, easy to diff):
{
  "pc": "356473",
  "gh_id": "3004608",
  "city": "East Boston",
  "address": "354-356 Bennington St",
  "fetched_at": "2026-04-24T18:35:00",
  "open_now": true,
  "items":    [{"id": "276252953408", "name": "...", "category": "Iced Drinks",
                "available": true}],
  "variants": [{"id": "276252955664", "name": "Medium",
                "parent": "Original Blend Iced Coffee", "available": true}],
}
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api"))
import refresh  # noqa: E402

ROOT = Path(__file__).parent
SNAP_DIR = ROOT / "gh_snapshots"
SNAP_DIR.mkdir(exist_ok=True)


def snapshot_store(store):
    try:
        tok = refresh.get_token()
        r = refresh._request_restaurant(store["gh_id"], tok)
        if r.status_code == 401:
            tok = refresh.get_token(force=True)
            r = refresh._request_restaurant(store["gh_id"], tok)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        return {"pc": store["pc"], "gh_id": store["gh_id"],
                "city": store["city"], "address": store["address"],
                "error": str(e), "items": [], "variants": []}

    rest = data.get("restaurant") or {}
    open_now = (data.get("restaurant_availability") or {}).get("open")

    items, variants = [], []
    for cat in rest.get("menu_category_list") or []:
        cat_name = cat.get("name") or ""
        for it in cat.get("menu_item_list") or []:
            name = it.get("name") or it.get("description") or "?"
            items.append({
                "id": str(it.get("id", "")),
                "name": name,
                "category": cat_name,
                "available": bool(it.get("available")),
            })
            for cc in it.get("choice_category_list") or []:
                cc_name = cc.get("name") or cc.get("description") or ""
                for opt in cc.get("choice_option_list") or []:
                    variants.append({
                        "id": str(opt.get("id", "")),
                        "name": opt.get("description") or opt.get("name") or "?",
                        "parent": f"{name} / {cc_name}",
                        "available": bool(opt.get("available")),
                    })

    return {
        "pc": store["pc"],
        "gh_id": store["gh_id"],
        "city": store["city"],
        "address": store["address"],
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "open_now": open_now,
        "items": items,
        "variants": variants,
    }


def main():
    stores = json.loads((ROOT.parent / "stores.json").read_text())
    live = [s for s in stores if s.get("gh_id")]
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    start = time.time()
    results = [None] * len(live)
    with ThreadPoolExecutor(max_workers=12) as pool:
        fut_map = {pool.submit(snapshot_store, s): i for i, s in enumerate(live)}
        for fut in as_completed(fut_map):
            results[fut_map[fut]] = fut.result()

    ok = err = 0
    for snap in results:
        path = SNAP_DIR / f"{snap['pc']}_{ts}.json"
        path.write_text(json.dumps(snap, separators=(",", ":")))
        if snap.get("error"):
            err += 1
        else:
            ok += 1

    elapsed = round(time.time() - start, 2)
    print(f"snapshot {ts}: {ok} ok, {err} error in {elapsed}s -> {SNAP_DIR}")


if __name__ == "__main__":
    main()
