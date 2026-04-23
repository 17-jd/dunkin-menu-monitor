"""Compare the two most-recent snapshots per store and generate reports/report.html.

Flags:
- MISSING: item present yesterday, absent today (dropped from menu — POS sync issue)
- NEW:     item absent yesterday, present today (added or returned)
- SOLD_OUT: item present both days, flipped to sold-out today
- BACK:    item present both days, was sold out, now back

Against the very first run (no prior snapshot) everything is treated as a baseline —
no alerts, just the current state.
"""
import json
from datetime import datetime
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).parent
SNAP = ROOT / "snapshots"
REPORTS = ROOT / "reports"
REPORTS.mkdir(exist_ok=True)
STORES = json.loads((ROOT / "stores.json").read_text(encoding="utf-8"))


def latest_two(pc):
    files = sorted(SNAP.glob(f"{pc}_*.json"))
    return files[-2:] if len(files) >= 2 else files[-1:]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def diff_store(pc):
    snaps = latest_two(pc)
    if not snaps:
        return None
    today = load(snaps[-1])
    if "error" in today:
        return {"pc": pc, "error": today["error"], "today": today}
    if len(snaps) < 2:
        return {"pc": pc, "baseline": True, "today": today}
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
    if diff.get("error"):
        return f'<div class="store crit"><h2>{hdr}</h2><div class="meta">{pc} · scrape error</div><div>{diff["error"]}</div></div>'
    if diff.get("baseline"):
        return (f'<div class="store ok"><h2>{hdr}</h2>'
                f'<div class="meta">{pc} · baseline snapshot · {today["item_count"]} items</div>'
                f'<div class="muted">No previous snapshot — baseline recorded, diffs start tomorrow.</div></div>')

    miss, so, add, back = diff["missing"], diff["sold_out"], diff["added"], diff["back"]
    severity = "ok"
    if miss or so:
        severity = "crit" if (len(miss) + len(so)) >= 3 else "warn"
    meta = (f'{pc} · {diff["yesterday_date"]} → {diff["today_date"]} · '
            f'{today["item_count"]} items today ({today.get("sold_out_count",0)} sold out) · '
            f'<a href="{today["url"]}" target="_blank">DoorDash</a>')
    parts = [f'<div class="store {severity}"><h2>{hdr}</h2><div class="meta">{meta}</div>']

    def list_items(title, cls, items):
        if not items:
            return ""
        chips = "".join(f'<span class="chip {cls}">{i.get("name","?")}</span>' for i in items)
        return f'<div class="section"><h3>{title}</h3>{chips}</div>'

    parts.append(list_items(f"Missing ({len(miss)})", "missing", miss))
    parts.append(list_items(f"Now sold out ({len(so)})", "soldout", so))
    parts.append(list_items(f"Back in stock ({len(back)})", "back", back))
    parts.append(list_items(f"New ({len(add)})", "added", add))
    if not (miss or so or back or add):
        parts.append('<div class="muted">No changes.</div>')
    parts.append("</div>")
    return "".join(parts)


def main():
    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = []
    tot_missing = tot_soldout = tot_stores_crit = 0
    for s in STORES:
        d = diff_store(s["pc"])
        rows.append(row_html(s, d))
        if d and not d.get("baseline") and not d.get("error"):
            tot_missing += len(d["missing"])
            tot_soldout += len(d["sold_out"])
            if d["missing"] or d["sold_out"]:
                tot_stores_crit += 1

    body = [HTML_HEAD,
            f'<h1>Menu Diff Report</h1><div class="sub">Generated {today}</div>',
            '<div class="summary">',
            f'<div class="kpi"><b>{len(STORES)}</b><small>Stores Tracked</small></div>',
            f'<div class="kpi"><b>{tot_stores_crit}</b><small>Stores w/ Issues</small></div>',
            f'<div class="kpi"><b>{tot_missing}</b><small>Missing Items</small></div>',
            f'<div class="kpi"><b>{tot_soldout}</b><small>Newly Sold Out</small></div>',
            '</div>']
    body.extend(rows)
    body.append("</body></html>")

    out = REPORTS / "report.html"
    out.write_text("".join(body), encoding="utf-8")
    print(f"Report written: {out}")
    print(f"  Stores with issues: {tot_stores_crit} | Missing: {tot_missing} | Newly sold out: {tot_soldout}")


if __name__ == "__main__":
    main()
