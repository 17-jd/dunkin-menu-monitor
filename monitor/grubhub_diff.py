"""Diff the two most-recent Grubhub snapshots per store and emit change events.

Event types per store:
  SOLD_OUT    available=true -> false (item or variant)
  RESTOCK     available=false -> true
  ADDED       appeared in today's menu (new id)
  REMOVED     disappeared from today's menu (lost id)
  STORE_OPEN / STORE_CLOSED   open_now flipped

Outputs:
  gh_reports/changes_<timestamp>.txt    human-readable, only stores with changes
  gh_reports/changes.jsonl              append-only feed, one JSON event per line
  stdout                                 one-line summary

Optional: if GH_DIFF_WEBHOOK is set, POSTs the summary + events as JSON.
"""
import json
import os
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
SNAP_DIR = ROOT / "gh_snapshots"
REPORT_DIR = ROOT / "gh_reports"
REPORT_DIR.mkdir(exist_ok=True)
FEED = REPORT_DIR / "changes.jsonl"


def latest_two(pc):
    files = sorted(SNAP_DIR.glob(f"{pc}_*.json"))
    return files[-2:] if len(files) >= 2 else files[-1:]


def index(snap, key):
    return {x["id"]: x for x in snap.get(key, []) if x.get("id")}


def diff_store(pc):
    files = latest_two(pc)
    if len(files) < 2:
        return None
    prev = json.loads(files[-2].read_text())
    curr = json.loads(files[-1].read_text())
    events = []

    if prev.get("open_now") and not curr.get("open_now"):
        events.append({"type": "STORE_CLOSED", "scope": "store"})
    elif (not prev.get("open_now")) and curr.get("open_now"):
        events.append({"type": "STORE_OPEN", "scope": "store"})

    for key in ("items", "variants"):
        p = index(prev, key)
        c = index(curr, key)
        for iid, pi in p.items():
            ci = c.get(iid)
            if ci is None:
                events.append({"type": "REMOVED", "scope": key,
                               "name": pi["name"],
                               "context": pi.get("category") or pi.get("parent", "")})
                continue
            if pi.get("available") and not ci.get("available"):
                events.append({"type": "SOLD_OUT", "scope": key,
                               "name": ci["name"],
                               "context": ci.get("category") or ci.get("parent", "")})
            elif (not pi.get("available")) and ci.get("available"):
                events.append({"type": "RESTOCK", "scope": key,
                               "name": ci["name"],
                               "context": ci.get("category") or ci.get("parent", "")})
        for iid, ci in c.items():
            if iid not in p:
                events.append({"type": "ADDED", "scope": key,
                               "name": ci["name"],
                               "context": ci.get("category") or ci.get("parent", "")})

    return {
        "pc": pc,
        "gh_id": curr.get("gh_id"),
        "city": curr.get("city"),
        "address": curr.get("address"),
        "prev_at": prev.get("fetched_at"),
        "curr_at": curr.get("fetched_at"),
        "events": events,
    }


def main():
    stores = json.loads((ROOT.parent / "stores.json").read_text())
    live = [s for s in stores if s.get("gh_id")]
    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    all_diffs = []
    counts = defaultdict(int)
    for s in live:
        d = diff_store(s["pc"])
        if d and d["events"]:
            all_diffs.append(d)
            for e in d["events"]:
                counts[e["type"]] += 1

    # Append events to JSONL feed
    with FEED.open("a") as f:
        for d in all_diffs:
            for e in d["events"]:
                f.write(json.dumps({"run_at": run_at,
                                    "pc": d["pc"],
                                    "city": d["city"],
                                    "address": d["address"],
                                    **e}) + "\n")

    # Human-readable report
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = REPORT_DIR / f"changes_{ts}.txt"
    lines = [f"Grubhub change report — {run_at}",
             f"Events: {dict(counts) if counts else 'none'}",
             ""]
    if not all_diffs:
        lines.append("No changes since previous snapshot.")
    for d in all_diffs:
        lines.append(f"--- {d['pc']} | {d['city']} — {d['address']} "
                     f"({d['prev_at']} -> {d['curr_at']}) ---")
        for e in d["events"]:
            ctx = f" [{e['context']}]" if e.get("context") else ""
            name = e.get("name", "")
            lines.append(f"  {e['type']:10s} {e['scope']:8s} {name}{ctx}")
        lines.append("")
    report_path.write_text("\n".join(lines))

    # Stdout summary
    if counts:
        summary = "  ".join(f"{k}={v}" for k, v in counts.items())
        print(f"diff {run_at}: {summary} across {len(all_diffs)} store(s) -> {report_path.name}")
    else:
        print(f"diff {run_at}: no changes")

    # Optional webhook
    hook = os.environ.get("GH_DIFF_WEBHOOK")
    if hook and all_diffs:
        payload = {"run_at": run_at, "counts": dict(counts), "stores": all_diffs}
        body = json.dumps(payload).encode()
        try:
            req = urllib.request.Request(hook, data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                print(f"webhook: {resp.status}")
        except Exception as e:
            print(f"webhook failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
