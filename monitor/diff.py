"""Compare the two most-recent snapshots per store and generate reports/report.html.

Two classes of alerts:

1. Fleet-wide outliers (comparing today's snapshots across all 26 stores):
   - FLEET_MISSING: item present at >=75% of peers but absent at this store.
     This catches POS-sync issues on day 1 — no prior snapshot needed.

2. Day-over-day diff (comparing this store's two most-recent snapshots):
   - MISSING: item present yesterday, absent today (dropped from menu)
   - NEW:     item absent yesterday, present today (added/returned)
   - SOLD_OUT: item present both days, flipped to sold-out today
   - BACK:    item was sold out yesterday, available today
"""
import json
import re
from datetime import datetime
from pathlib import Path
from collections import defaultdict


def norm_name(s):
    return re.sub(r"\s+", " ", s.strip().lower())

ROOT = Path(__file__).parent
SNAP = ROOT / "snapshots"
REPORTS = ROOT / "reports"
REPORTS.mkdir(exist_ok=True)
STORES = json.loads((ROOT.parent / "stores.json").read_text(encoding="utf-8"))


def latest_two(pc):
    files = sorted(SNAP.glob(f"{pc}_*.json"))
    return files[-2:] if len(files) >= 2 else files[-1:]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def latest_today_per_store():
    """Return {pc: snapshot_dict} for the most recent snapshot of each store."""
    out = {}
    for f in sorted(SNAP.glob("*_*.json")):
        pc = f.stem.split("_", 1)[0]
        out[pc] = load(f)
    return out


def fleet_missing_items(threshold_pct=0.75):
    """For each store, list items present at >=threshold_pct of peers but missing here.

    Returns {pc: [{"name": str, "peers_have_it": int, "total_peers": int}, ...]}.
    """
    today = latest_today_per_store()
    # only consider stores with valid scrapes (>= 50 items, rough floor)
    healthy = {pc: s for pc, s in today.items() if s.get("item_count", 0) >= 50}
    total_peers = len(healthy) - 1  # exclude self
    if total_peers <= 0:
        return {}

    # Map normalized name -> set of PCs that carry it
    presence = defaultdict(set)
    canon = {}
    for pc, s in healthy.items():
        for it in s["items"]:
            k = norm_name(it["name"])
            presence[k].add(pc)
            canon[k] = it["name"]

    results = {}
    for pc, s in today.items():
        have = {norm_name(it["name"]) for it in s.get("items", [])}
        missing = []
        for k, stores in presence.items():
            peers_with = len(stores - {pc})
            if k in have:
                continue
            if peers_with / total_peers >= threshold_pct:
                missing.append({
                    "name": canon[k],
                    "peers_have_it": peers_with,
                    "total_peers": total_peers,
                })
        missing.sort(key=lambda x: -x["peers_have_it"])
        results[pc] = missing
    return results


def diff_store(pc, fleet_gaps):
    snaps = latest_two(pc)
    if not snaps:
        return None
    today = load(snaps[-1])
    fleet_miss = fleet_gaps.get(pc, [])
    if "error" in today:
        return {"pc": pc, "error": today["error"], "today": today, "fleet_missing": fleet_miss}
    if len(snaps) < 2:
        return {"pc": pc, "baseline": True, "today": today, "fleet_missing": fleet_miss}
    yesterday = load(snaps[-2])

    y_items = {i["id"]: i for i in yesterday.get("items", [])}
    t_items = {i["id"]: i for i in today.get("items", [])}

    missing, added, sold_out, back = [], [], [], []
    for iid, yi in y_items.items():
        ti = t_items.get(iid)
        if not ti:
            missing.append(yi)
        else:
            if not yi.get("sold_out") and ti.get("sold_out"):
                sold_out.append(ti)
            elif yi.get("sold_out") and not ti.get("sold_out"):
                back.append(ti)
    for iid, ti in t_items.items():
        if iid not in y_items:
            added.append(ti)

    return {
        "pc": pc,
        "today": today,
        "yesterday_date": snaps[-2].stem.split("_", 1)[1],
        "today_date": snaps[-1].stem.split("_", 1)[1],
        "missing": missing,
        "added": added,
        "sold_out": sold_out,
        "back": back,
        "fleet_missing": fleet_miss,
        "baseline": False,
    }


HTML_HEAD = """<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Menu Diff Report</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#faf6ef;color:#1a1410;padding:24px;max-width:1400px;margin:0 auto}
h1{font-size:32px;border-bottom:3px solid #1a1410;padding-bottom:12px;margin-bottom:8px}
.sub{color:#6b3410;font-size:12px;letter-spacing:.1em;text-transform:uppercase;margin-bottom:24px}
.summary{display:flex;gap:20px;margin-bottom:24px;flex-wrap:wrap}
.kpi{padding:12px 20px;background:#fff;border:1px solid #ddd;border-radius:8px;min-width:120px}
.kpi b{font-size:28px;display:block}
.kpi small{color:#6b3410;font-size:10px;text-transform:uppercase;letter-spacing:.1em}
.store{background:#fff;border:1px solid #ddd;border-radius:10px;padding:16px 20px;margin-bottom:14px}
.store h2{font-size:18px;margin-bottom:4px}
.store .meta{font-size:11px;color:#6b3410;text-transform:uppercase;letter-spacing:.1em;margin-bottom:12px}
.ok{border-left:5px solid #2d7a3e}
.warn{border-left:5px solid #e8a83a}
.crit{border-left:5px solid #c0392b}
.chip{display:inline-block;padding:2px 8px;border-radius:12px;font-size:11px;margin-right:6px;margin-bottom:4px;font-weight:600}
.chip.missing{background:#fde4e1;color:#c0392b}
.chip.fleet{background:#fce1f0;color:#a01464}
.chip.soldout{background:#fff3d6;color:#8a5d00}
.chip.added{background:#dff3e1;color:#1f5d2c}
.chip.back{background:#e2ecff;color:#1a3a8a}
.muted{color:#888;font-size:12px}
.section{margin-top:8px}
.section h3{font-size:11px;text-transform:uppercase;letter-spacing:.15em;color:#6b3410;margin-bottom:4px}
a{color:#d63972}
</style></head><body>
"""


def row_html(store_meta, diff):
    if not diff:
        return f'<div class="store muted"><b>{store_meta["city"]} — {store_meta["address"]}</b> ({store_meta["pc"]}): no snapshot</div>'
    today = diff["today"]
    pc = diff["pc"]
    hdr = f'{today.get("city", store_meta["city"])} — {today.get("address", store_meta["address"])}'
    fleet_miss = diff.get("fleet_missing", [])

    if diff.get("error"):
        return f'<div class="store crit"><h2>{hdr}</h2><div class="meta">{pc} · scrape error</div><div>{diff["error"]}</div></div>'

    def list_items(title, cls, items, name_key="name"):
        if not items:
            return ""
        chips = []
        for i in items:
            label = i.get(name_key, "?")
            if "peers_have_it" in i:
                label = f'{label} <small>({i["peers_have_it"]}/{i["total_peers"]} peers)</small>'
            chips.append(f'<span class="chip {cls}">{label}</span>')
        return f'<div class="section"><h3>{title}</h3>{"".join(chips)}</div>'

    if diff.get("baseline"):
        # Day-1 behaviour: still show fleet-wide gaps if any
        severity = "ok"
        if len(fleet_miss) >= 3:
            severity = "crit"
        elif fleet_miss:
            severity = "warn"
        meta = (f'{pc} · baseline snapshot · {today["item_count"]} items · '
                f'<a href="{today["url"]}" target="_blank">DoorDash</a>')
        parts = [f'<div class="store {severity}"><h2>{hdr}</h2><div class="meta">{meta}</div>']
        parts.append(list_items(f"Fleet gap ({len(fleet_miss)})", "fleet", fleet_miss))
        if not fleet_miss:
            parts.append('<div class="muted">Baseline recorded — no fleet gaps. Day-over-day diffs start tomorrow.</div>')
        parts.append("</div>")
        return "".join(parts)

    miss, so, add, back = diff["missing"], diff["sold_out"], diff["added"], diff["back"]
    severity = "ok"
    issue_count = len(miss) + len(so) + len(fleet_miss)
    if issue_count >= 3:
        severity = "crit"
    elif issue_count >= 1:
        severity = "warn"
    meta = (f'{pc} · {diff["yesterday_date"]} → {diff["today_date"]} · '
            f'{today["item_count"]} items today ({today.get("sold_out_count",0)} sold out) · '
            f'<a href="{today["url"]}" target="_blank">DoorDash</a>')
    parts = [f'<div class="store {severity}"><h2>{hdr}</h2><div class="meta">{meta}</div>']
    parts.append(list_items(f"Fleet gap ({len(fleet_miss)})", "fleet", fleet_miss))
    parts.append(list_items(f"Missing vs yesterday ({len(miss)})", "missing", miss))
    parts.append(list_items(f"Now sold out ({len(so)})", "soldout", so))
    parts.append(list_items(f"Back in stock ({len(back)})", "back", back))
    parts.append(list_items(f"New ({len(add)})", "added", add))
    if not (miss or so or back or add or fleet_miss):
        parts.append('<div class="muted">No changes, no fleet gaps.</div>')
    parts.append("</div>")
    return "".join(parts)


SEVERITY_ORDER = {"crit": 0, "warn": 1, "ok": 2, "muted": 3}


def main():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    fleet_gaps = fleet_missing_items()

    diffs = []
    for s in STORES:
        d = diff_store(s["pc"], fleet_gaps)
        diffs.append((s, d))

    # Count for KPIs
    tot_fleet_gaps = sum(len(d["fleet_missing"]) for _, d in diffs if d)
    tot_missing = sum(len(d.get("missing", [])) for _, d in diffs if d and not d.get("baseline"))
    tot_soldout = sum(len(d.get("sold_out", [])) for _, d in diffs if d and not d.get("baseline"))
    stores_with_issues = sum(
        1 for _, d in diffs
        if d and (d.get("fleet_missing") or d.get("missing") or d.get("sold_out"))
    )

    # Sort: worst first
    def sort_key(pair):
        s, d = pair
        if not d:
            return (9, s["city"])
        if d.get("error"):
            return (0, s["city"])
        issues = len(d.get("fleet_missing", [])) + len(d.get("missing", [])) + len(d.get("sold_out", []))
        return (-issues, s["city"])
    diffs.sort(key=sort_key)

    rows = [row_html(s, d) for s, d in diffs]

    body = [HTML_HEAD,
            f'<h1>Menu Diff Report</h1><div class="sub">Generated {now}</div>',
            '<div class="summary">',
            f'<div class="kpi"><b>{len(STORES)}</b><small>Stores Tracked</small></div>',
            f'<div class="kpi"><b>{stores_with_issues}</b><small>Stores w/ Issues</small></div>',
            f'<div class="kpi"><b>{tot_fleet_gaps}</b><small>Fleet Gaps</small></div>',
            f'<div class="kpi"><b>{tot_missing}</b><small>Missing vs Yesterday</small></div>',
            f'<div class="kpi"><b>{tot_soldout}</b><small>Newly Sold Out</small></div>',
            '</div>']
    body.extend(rows)
    body.append("</body></html>")

    out = REPORTS / "report.html"
    out.write_text("".join(body), encoding="utf-8")
    print(f"Report written: {out}")
    print(f"  Stores with issues: {stores_with_issues}")
    print(f"  Fleet gaps: {tot_fleet_gaps} | Missing vs yesterday: {tot_missing} | Newly sold out: {tot_soldout}")


if __name__ == "__main__":
    main()
