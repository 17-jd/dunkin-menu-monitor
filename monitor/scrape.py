"""Scrape DoorDash per-store menus and save a timestamped snapshot per store.

Snapshot shape:
{
  "pc": "307989",
  "scraped_at": "2026-04-23T07:15:00",
  "url": "...",
  "item_count": 104,
  "sold_out_count": 0,
  "items": [
    {"id": "2166146506", "name": "Original Blend Iced Coffee", "price": "$3.49", "sold_out": false},
    ...
  ]
}
"""
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

ROOT = Path(__file__).parent
STORES = json.loads((ROOT.parent / "stores.json").read_text(encoding="utf-8"))
SNAP_DIR = ROOT / "snapshots"
SNAP_DIR.mkdir(exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

SOLD_OUT_RE = re.compile(r"\bsold out\b|\bout of stock\b|\bunavailable\b", re.I)


HARVEST_JS = """
    () => Array.from(document.querySelectorAll('[data-testid="MenuItem"]')).map(el => {
        const id = el.getAttribute('data-item-id') || '';
        const titleEl = el.querySelector('[data-telemetry-id="storeMenuItem.title"]');
        const priceEl = el.querySelector('[data-testid="StoreMenuItemPrice"]');
        const text = (el.innerText || '').toLowerCase();
        return {
            id,
            name: titleEl ? titleEl.innerText.trim() : '',
            price: priceEl ? priceEl.innerText.trim() : '',
            sold_out: /\\bsold out\\b|\\bout of stock\\b/.test(text)
        };
    })
"""


def scrape_store(page, store):
    url = store["dd"]
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_selector('[data-testid="MenuItem"]', timeout=25000)
    except PwTimeout:
        return {"pc": store["pc"], "url": url, "error": "menu did not render", "items": []}

    # Virtualized list: harvest items on every scroll pass and merge by id.
    collected = {}
    stable_passes = 0
    last_known = 0
    for _ in range(60):
        batch = page.evaluate(HARVEST_JS)
        for it in batch:
            if it["id"] and it["name"]:
                # If a record shows sold_out=true, keep that (don't overwrite with false seen elsewhere)
                prev = collected.get(it["id"])
                if prev and prev.get("sold_out") and not it["sold_out"]:
                    continue
                collected[it["id"]] = it

        page.mouse.wheel(0, 1800)
        page.wait_for_timeout(450)

        if len(collected) == last_known:
            stable_passes += 1
        else:
            stable_passes = 0
            last_known = len(collected)

        at_bottom = page.evaluate("window.scrollY + window.innerHeight >= document.body.scrollHeight - 5")
        if at_bottom and stable_passes >= 3:
            break

    # Final sweep after settled
    batch = page.evaluate(HARVEST_JS)
    for it in batch:
        if it["id"] and it["name"] and it["id"] not in collected:
            collected[it["id"]] = it

    items = list(collected.values())
    return {
        "pc": store["pc"],
        "address": store["address"],
        "city": store["city"],
        "url": url,
        "scraped_at": datetime.now().isoformat(timespec="seconds"),
        "item_count": len(items),
        "sold_out_count": sum(1 for i in items if i["sold_out"]),
        "items": items,
    }


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    only_pc = sys.argv[1] if len(sys.argv) > 1 else None
    targets = [s for s in STORES if (only_pc is None or s["pc"] == only_pc)]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        for i, store in enumerate(targets, 1):
            label = f"{store['city']} — {store['address']} ({store['pc']})"
            print(f"[{i}/{len(targets)}] {label}")
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1400, "height": 3200}, locale="en-US")
            page = ctx.new_page()
            page.set_default_timeout(30000)
            try:
                snap = scrape_store(page, store)
            except Exception as e:
                snap = {"pc": store["pc"], "url": store["dd"], "error": str(e), "items": []}
                print(f"    ERROR: {e}")
            finally:
                ctx.close()
            out = SNAP_DIR / f"{store['pc']}_{today}.json"
            out.write_text(json.dumps(snap, indent=2), encoding="utf-8")
            ic = snap.get("item_count", 0)
            so = snap.get("sold_out_count", 0)
            print(f"    {ic} items, {so} sold out -> {out.name}")
            time.sleep(2)

        browser.close()


if __name__ == "__main__":
    main()
