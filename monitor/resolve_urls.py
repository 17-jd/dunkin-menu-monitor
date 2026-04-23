"""Resolve per-store DoorDash URLs for the 14 stores that only have city-level fallback.

Approach: visit each unique DoorDash city page, collect all links pointing to /store/,
read the visible address/name for each card, fuzzy-match to our target address.
"""
import json
import re
import time
from pathlib import Path
from difflib import SequenceMatcher
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 14 stores missing per-store DoorDash URLs (extracted from menu-monitor-v3.html)
MISSING = [
    {"pc": "351431", "address": "78 West Main St.",         "city": "Hopkinton",   "city_page": "https://www.doordash.com/city/hopkinton-ma/b/dunkin/"},
    {"pc": "353410", "address": "117 West Central St. Unit A","city": "Natick",      "city_page": "https://www.doordash.com/city/natick-ma/b/dunkin/"},
    {"pc": "302800", "address": "334 Waverly St.",           "city": "Framingham",  "city_page": "https://www.doordash.com/city/framingham-ma/b/dunkin/"},
    {"pc": "330278", "address": "123 Union St.",             "city": "Ashland",     "city_page": "https://www.doordash.com/city/ashland-ma/b/dunkin/"},
    {"pc": "350754", "address": "190 Pond St.",              "city": "Ashland",     "city_page": "https://www.doordash.com/city/ashland-ma/b/dunkin/"},
    {"pc": "363549", "address": "23 South Main St.",         "city": "Sherborn",    "city_page": "https://www.doordash.com/city/sherborn-ma/b/dunkin/"},
    {"pc": "336720", "address": "50 East Central St.",       "city": "Natick",      "city_page": "https://www.doordash.com/city/natick-ma/b/dunkin/"},
    {"pc": "340571", "address": "441 Washington St.",        "city": "Holliston",   "city_page": "https://www.doordash.com/city/holliston-ma/b/dunkin/"},
    {"pc": "337721", "address": "20 Main St",                "city": "Winthrop",    "city_page": "https://www.doordash.com/city/winthrop-ma/b/dunkin/"},
    {"pc": "356473", "address": "354-356 Bennington St",     "city": "East Boston", "city_page": "https://www.doordash.com/city/boston-ma/b/dunkin/"},
    {"pc": "336711", "address": "555 North Shore Rd",        "city": "Revere",      "city_page": "https://www.doordash.com/city/revere-ma/b/dunkin/"},
    {"pc": "336411", "address": "1001 Cambridge St",         "city": "Cambridge",   "city_page": "https://www.doordash.com/city/cambridge-ma/b/dunkin/"},
    {"pc": "308377", "address": "14 McGrath Hwy",            "city": "Somerville",  "city_page": "https://www.doordash.com/city/somerville-ma/b/dunkin/"},
    {"pc": "332268", "address": "105 North St",              "city": "Salem",       "city_page": "https://www.doordash.com/city/salem-ma/b/dunkin/"},
]


def normalize(s):
    s = s.lower()
    s = re.sub(r"\b(st|str|street)\.?\b", "st", s)
    s = re.sub(r"\b(rd|road)\.?\b", "rd", s)
    s = re.sub(r"\b(hwy|highway)\.?\b", "hwy", s)
    s = re.sub(r"\b(ave|avenue)\.?\b", "ave", s)
    s = re.sub(r"\b(e|east)\b", "e", s)
    s = re.sub(r"\b(w|west)\b", "w", s)
    s = re.sub(r"\b(n|north)\b", "n", s)
    s = re.sub(r"\b(s|south)\b", "s", s)
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


ADDR_RE = re.compile(r"(\d[\d\-]*\s+[A-Za-z0-9\.\'\s]+?),\s*[A-Za-z\.\s]+?,\s*MA\s*\d{5}")


def extract_dunkin_stores(page):
    """Return list of {address, href} by pairing page-order URLs with page-order addresses."""
    for _ in range(8):
        page.mouse.wheel(0, 2500)
        page.wait_for_timeout(400)
    # Unique /store/ URLs in page order
    urls = page.evaluate("""
        () => {
            const seen = new Set(), out = [];
            document.querySelectorAll('a[href*="/store/"]').forEach(a => {
                const h = a.href.split('?')[0];
                if (!seen.has(h)) { seen.add(h); out.push(h); }
            });
            return out;
        }
    """)
    body = page.evaluate("() => document.body.innerText")
    addresses = [m.group(1).strip() for m in ADDR_RE.finditer(body)]
    n = min(len(urls), len(addresses))
    return [{"href": urls[i], "text": addresses[i]} for i in range(n)]


def score(addr, text):
    a = normalize(addr)
    t = normalize(text)
    # strong bonus if the street number is present
    num = a.split(" ")[0] if a.split(" ") else ""
    bonus = 0.3 if num and num in t else 0.0
    return SequenceMatcher(None, a, t).ratio() + bonus


def resolve_city(page, city_url, targets_in_city):
    url = city_url.replace("/dunkin/", "/dunkin%27-436529/")
    rows = []
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=35000)
        print(f"    [debug] loaded {url}  status={resp.status if resp else '?'}")
        page.wait_for_timeout(4000)
        rows = extract_dunkin_stores(page)
    except Exception as e:
        print(f"    failed to load {url}: {e}")
    # Filter to dunkin-only store links
    rows = [r for r in rows if "dunkin" in r["href"].lower() or "dunkin" in r["text"].lower()]
    print(f"    [debug] extracted {len(rows)} candidate rows")
    for r in rows[:5]:
        print(f"    [debug]   {r['href']}  <-  {r['text']!r}")
    results = []
    for target in targets_in_city:
        best, best_s = None, 0.0
        for r in rows:
            s = score(target["address"], r["text"])
            if s > best_s:
                best_s, best = s, r
        results.append((target, best, best_s))
    return results


def main():
    out = []
    by_city = {}
    for m in MISSING:
        by_city.setdefault(m["city_page"], []).append(m)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for city_url, targets in by_city.items():
            print(f"\n=== {city_url} ({len(targets)} store(s)) ===")
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1400, "height": 2400}, locale="en-US")
            page = ctx.new_page()
            try:
                results = resolve_city(page, city_url, targets)
                for target, best, s in results:
                    print(f"  {target['pc']}  {target['address']}")
                    if best:
                        print(f"      match: {best['href']}  (score={s:.2f})")
                        print(f"      text:  {best['text'].splitlines()[0][:120]}")
                        out.append({"pc": target["pc"], "address": target["address"], "city": target["city"], "dd": best["href"], "score": round(s, 2)})
                    else:
                        print("      NO MATCH")
                        out.append({"pc": target["pc"], "address": target["address"], "city": target["city"], "dd": None, "score": 0})
            finally:
                ctx.close()
            time.sleep(1)
        browser.close()

    (ROOT / "resolved_urls.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("\nWrote resolved_urls.json")


if __name__ == "__main__":
    main()
