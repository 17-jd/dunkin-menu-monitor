"""Bounded Grubhub search PoC for a bug bounty report.

This script checks whether restaurant search results expose stable restaurant
IDs and whether a small number of Dunkin results can be correlated to the
restaurant detail endpoint. It intentionally limits collection to a few pages
and stores only evidence-level metadata, not full menus.
"""

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).parent
OUT_FILE = ROOT / "bug_bounty_search_evidence.json"

SEARCH_URL = "https://api-gtm.grubhub.com/restaurants/search/search_listing"
AUTH_URL = "https://api-gtm.grubhub.com/auth"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.grubhub.com",
    "Referer": "https://www.grubhub.com/",
}


def get_token() -> str:
    env_token = os.getenv("GRUBHUB_TOKEN")
    if env_token:
        return env_token

    response = requests.post(
        AUTH_URL,
        json={
            "brand": "GRUBHUB",
            "client_id": "beta_UmWlpstzQSFmocLy3h1UieYcVST",
            "device_id": "bug-bounty-evidence",
            "scope": "anonymous",
        },
        headers=BASE_HEADERS,
        timeout=15,
    )
    response.raise_for_status()
    return response.json()["session_handle"]["access_token"]


def dig(obj: Any, path: tuple[str, ...]) -> Any:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def find_restaurant_lists(obj: Any) -> list[list[dict[str, Any]]]:
    found: list[list[dict[str, Any]]] = []

    def walk(value: Any) -> None:
        if isinstance(value, list):
            dicts = [item for item in value if isinstance(item, dict)]
            if dicts and any(extract_id(item) and extract_name(item) for item in dicts):
                found.append(dicts)
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for child in value.values():
                walk(child)

    walk(obj)
    return found


def extract_name(item: dict[str, Any]) -> str | None:
    for path in (
        ("name",),
        ("restaurant_name",),
        ("restaurant", "name"),
        ("merchant", "name"),
    ):
        value = dig(item, path)
        if value:
            return str(value)
    return None


def extract_id(item: dict[str, Any]) -> str | None:
    for path in (
        ("id",),
        ("restaurant_id",),
        ("restaurantId",),
        ("entity_id",),
        ("merchant_id",),
        ("restaurant", "id"),
        ("merchant", "id"),
    ):
        value = dig(item, path)
        if value:
            return str(value)
    return None


def extract_address(item: dict[str, Any]) -> dict[str, str | None]:
    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    return {
        "street": address.get("street_address") or address.get("streetAddress"),
        "city": address.get("address_locality") or address.get("city"),
        "zip": address.get("postal_code") or address.get("zip"),
    }


def fetch_search_page(token: str, page_num: int, page_size: int) -> dict[str, Any]:
    headers = {**BASE_HEADERS, "Authorization": f"Bearer {token}"}
    response = requests.get(
        SEARCH_URL,
        params={
            "latitude": "42.3601",
            "longitude": "-71.0589",
            "pageSize": str(page_size),
            "pageNum": str(page_num),
            "orderMethod": "delivery",
        },
        headers=headers,
        timeout=20,
    )
    return {
        "status_code": response.status_code,
        "json": response.json() if response.headers.get("content-type", "").startswith("application/json") else None,
    }


def check_detail_endpoint(token: str, restaurant_id: str) -> dict[str, Any]:
    headers = {**BASE_HEADERS, "Authorization": f"Bearer {token}"}
    url = (
        f"https://api-gtm.grubhub.com/restaurants/{restaurant_id}"
        "?hideUnavailable=false&hideChoiceCategories=true&version=4&orderType=standard"
    )
    response = requests.get(url, headers=headers, timeout=20)
    result = {"status_code": response.status_code}
    if response.status_code == 200:
        body = response.json()
        restaurant = body.get("restaurant") or {}
        result.update(
            {
                "returned_name": restaurant.get("name"),
                "menu_category_count": len(restaurant.get("menu_category_list") or []),
                "menu_item_count": sum(
                    len(category.get("menu_item_list") or [])
                    for category in restaurant.get("menu_category_list") or []
                ),
            }
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Create bounded Grubhub search evidence.")
    parser.add_argument("--pages", type=int, default=2, choices=range(1, 4))
    parser.add_argument("--page-size", type=int, default=10, choices=range(1, 11))
    parser.add_argument("--detail-checks", type=int, default=2, choices=range(0, 4))
    args = parser.parse_args()

    token = get_token()
    evidence: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": {
            "location": "Boston, MA",
            "latitude": 42.3601,
            "longitude": -71.0589,
            "pages_requested": args.pages,
            "page_size": args.page_size,
            "detail_checks": args.detail_checks,
        },
        "search_status_codes": [],
        "search_records_with_id_and_name": 0,
        "sample_search_result_names": [],
        "dunkin_results": [],
    }

    seen_ids: set[str] = set()
    for page_num in range(1, args.pages + 1):
        page = fetch_search_page(token, page_num, args.page_size)
        evidence["search_status_codes"].append(
            {"page": page_num, "status_code": page["status_code"]}
        )
        body = page["json"] or {}
        for restaurants in find_restaurant_lists(body):
            for item in restaurants:
                name = extract_name(item) or ""
                restaurant_id = extract_id(item)
                if not restaurant_id or restaurant_id in seen_ids:
                    continue
                evidence["search_records_with_id_and_name"] += 1
                if len(evidence["sample_search_result_names"]) < 5:
                    evidence["sample_search_result_names"].append(name)
                if "dunkin" not in name.lower():
                    continue
                seen_ids.add(restaurant_id)
                evidence["dunkin_results"].append(
                    {
                        "name": name,
                        "restaurant_id": restaurant_id,
                        "address": extract_address(item),
                        "found_on_page": page_num,
                    }
                )
        time.sleep(1.0)

    for result in evidence["dunkin_results"][: args.detail_checks]:
        result["detail_endpoint_check"] = check_detail_endpoint(token, result["restaurant_id"])
        time.sleep(1.0)

    OUT_FILE.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"saved bounded evidence to {OUT_FILE}")
    print(f"dunkin results found in bounded sample: {len(evidence['dunkin_results'])}")


if __name__ == "__main__":
    main()
