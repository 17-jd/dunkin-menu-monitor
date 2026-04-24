"""Validate every entry in grubhub_ids_manual.json by calling the Grubhub API.

For each store with a gh_id:
  1. Fetch the restaurant record from api-gtm.grubhub.com/restaurants/{id}
  2. Compare the returned restaurant.address.street_address to the stored address
  3. Flag any mismatch on street number OR street name

Output:
  - console table: PASS / FAIL per store
  - grubhub_ids_validated.json: only stores that passed, ready for the dashboard
  - grubhub_ids_rejected.json: stores that failed with reason + suggested fix
"""
import json
import re
import sys
import time
from pathlib import Path
import requests

ROOT = Path(__file__).parent
IN_FILE = ROOT / "grubhub_ids_manual.json"
OK_FILE = ROOT / "grubhub_ids_validated.json"
BAD_FILE = ROOT / "grubhub_ids_rejected.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.grubhub.com",
    "Referer": "https://www.grubhub.com/",
}


def auth():
    r = requests.post(
        "https://api-gtm.grubhub.com/auth",
        json={"brand": "GRUBHUB", "client_id": "beta_UmWlpstzQSFmocLy3h1UieYcVST",
              "device_id": "web-probe", "scope": "anonymous"},
        headers=HEADERS, timeout=15,
    )
    r.raise_for_status()
    return r.json()["session_handle"]["access_token"]


def fetch(token, gh_id):
    h = {**HEADERS, "Authorization": f"Bearer {token}"}
    url = (f"https://api-gtm.grubhub.com/restaurants/{gh_id}"
           f"?hideUnavailable=false&hideChoiceCategories=true&version=4&orderType=standard")
    r = requests.get(url, headers=h, timeout=20)
    if r.status_code != 200:
        return None, f"http_{r.status_code}"
    j = r.json()
    rest = j.get("restaurant") or {}
    addr = rest.get("address") or {}
    return {
        "name": rest.get("name"),
        "street": addr.get("street_address"),
        "city": addr.get("address_locality"),
        "zip": addr.get("postal_code"),
        "phone": rest.get("phone_number"),
    }, None


def street_number(s):
    """Extract the first street number in the string (handles 'Citgo Gas Station, 150 North St')."""
    if not s:
        return None
    # replace dash so 13-15 Maverick → 13 15 Maverick
    s2 = s.replace("-", " ")
    m = re.search(r"\b(\d+)\b", s2)
    return m.group(1) if m else None


def strip_prefix_to_number(s):
    """'Citgo Gas Station, 150 North St' -> '150 North St' (keep only from first number on)."""
    if not s:
        return ""
    m = re.search(r"\d", s)
    return s[m.start():] if m else s


def normalize_street(s):
    """Lowercase, collapse whitespace, strip trailing punctuation and common suffixes."""
    if not s:
        return ""
    s = strip_prefix_to_number(s)
    s = s.lower().strip()
    s = re.sub(r"[.,]", "", s)
    s = re.sub(r"\s+", " ", s)
    # common abbreviations
    s = re.sub(r"\bstreet\b", "st", s)
    s = re.sub(r"\broad\b", "rd", s)
    s = re.sub(r"\bhighway\b", "hwy", s)
    s = re.sub(r"\bavenue\b", "ave", s)
    s = re.sub(r"\bsouth\b", "s", s)
    s = re.sub(r"\bnorth\b", "n", s)
    s = re.sub(r"\beast\b", "e", s)
    s = re.sub(r"\bwest\b", "w", s)
    s = re.sub(r"\bunit [a-z0-9]+\b", "", s)
    s = re.sub(r"\bste [a-z0-9]+\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


def street_match(stored, api):
    """Return (ok, reason)."""
    n_stored = street_number(stored)
    n_api = street_number(api)
    if n_stored and n_api and n_stored != n_api:
        return False, f"number mismatch: stored={n_stored} api={n_api}"
    ns_stored = normalize_street(stored)
    ns_api = normalize_street(api)
    # drop the leading number for name-only comparison
    name_stored = re.sub(r"^\d+(-\d+)?\s*", "", ns_stored)
    name_api = re.sub(r"^\d+(-\d+)?\s*", "", ns_api)
    # accept if one contains the other (e.g. "s main" vs "s main st")
    if not (name_stored and name_api and
            (name_stored in name_api or name_api in name_stored)):
        return False, f"street mismatch: stored='{ns_stored}' api='{ns_api}'"
    return True, "ok"


def main():
    entries = json.loads(IN_FILE.read_text(encoding="utf-8"))
    token = auth()
    print(f"auth ok — validating {sum(1 for e in entries if e['gh_id'])} of {len(entries)} stores")
    print()
    print(f"{'PC':<8} {'STATUS':<8} {'STORED ADDRESS':<36} {'GRUBHUB ADDRESS':<42} {'REASON'}")
    print("-" * 130)

    ok = []
    bad = []
    for e in entries:
        pc = e["pc"]
        stored = f"{e['address']}, {e['city']}"
        if not e["gh_id"]:
            print(f"{pc:<8} {'SKIP':<8} {stored:<36} {'(no gh_id)':<42} user flagged")
            bad.append({**e, "reason": "user flagged as mismatch, no id collected"})
            continue
        info, err = fetch(token, e["gh_id"])
        time.sleep(0.25)
        if err:
            print(f"{pc:<8} {'FAIL':<8} {stored:<36} {'(' + err + ')':<42} api error")
            bad.append({**e, "reason": f"api {err}"})
            continue
        api_street = info.get("street") or ""
        api_city = info.get("city") or ""
        api_addr = f"{api_street}, {api_city}"
        match_ok, reason = street_match(e["address"], api_street)
        if match_ok:
            print(f"{pc:<8} {'PASS':<8} {stored[:35]:<36} {api_addr[:41]:<42}")
            ok.append({**e, "gh_name": info.get("name"), "gh_street": api_street,
                       "gh_city": api_city, "gh_zip": info.get("zip"),
                       "gh_phone": info.get("phone")})
        else:
            print(f"{pc:<8} {'FAIL':<8} {stored[:35]:<36} {api_addr[:41]:<42} {reason}")
            bad.append({**e, "gh_street_api": api_street, "gh_city_api": api_city,
                        "gh_name_api": info.get("name"), "reason": reason})

    OK_FILE.write_text(json.dumps(ok, indent=2), encoding="utf-8")
    BAD_FILE.write_text(json.dumps(bad, indent=2), encoding="utf-8")

    print()
    print(f"=== SUMMARY ===")
    print(f"  passed: {len(ok)}")
    print(f"  failed: {len(bad)}")
    print(f"  saved:  {OK_FILE.name}  /  {BAD_FILE.name}")


if __name__ == "__main__":
    main()
