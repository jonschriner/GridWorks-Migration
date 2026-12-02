#!/usr/bin/env python3
"""
Read-only Smartsheet explorer.

Usage:
  export SMARTSHEET_TOKEN="your-api-token"

  # 1. Inventory every sheet your token can see (writes inventory.csv)
  python smartsheet_explore.py --list

  # 2. Deep-profile specific sheets (prints a report, saves JSON per sheet)
  python smartsheet_explore.py --sheet 1234567890 --sheet 9876543210

  # 3. Profile every sheet from the inventory (slower)
  python smartsheet_explore.py --all

Optional: --base-url https://api.smartsheet.eu/2.0  (EU)
                      https://api.smartsheetgov.com/2.0  (Gov)

Nothing here writes to Smartsheet. Only GET requests are used.
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import Counter

import requests

DEFAULT_BASE = "https://api.smartsheet.com/2.0"


class Client:
    def __init__(self, token, base_url):
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def get(self, path, params=None, retries=5):
        url = f"{self.base}{path}"
        for attempt in range(retries):
            r = self.s.get(url, params=params, timeout=60)
            if r.status_code == 429 or r.status_code >= 500:
                wait = 2 ** attempt * 5
                print(f"  ...{r.status_code}, retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Gave up on {url}")


def list_sheets(c):
    data = c.get("/sheets", {"includeAll": "true"})
    return data.get("data", [])


def safe_get(c, path, params=None):
    """Optional endpoints may be unavailable on some plans; don't crash."""
    try:
        return c.get(path, params)
    except requests.HTTPError as e:
        return {"_error": f"{e.response.status_code}: {e.response.text[:200]}"}


def profile_sheet(c, sheet_id):
    sheet = c.get(
        f"/sheets/{sheet_id}",
        {"include": "attachments,discussions,crossSheetReferences,filters,ownerInfo,source",
         "level": "2"},
    )
    if sheet is None:
        return None

    columns = sheet.get("columns", [])
    rows = sheet.get("rows", [])

    col_types = Counter(col.get("type") for col in columns)
    picklists = [col["title"] for col in columns if col.get("options")]
    sys_cols = [col["title"] for col in columns if col.get("systemColumnType")]

    formula_cells = 0
    cross_sheet_links = 0
    image_cells = 0
    hyperlink_cells = 0
    filled = Counter()
    for row in rows:
        for cell in row.get("cells", []):
            if cell.get("formula"):
                formula_cells += 1
            if cell.get("linkInFromCell") or cell.get("linksOutToCells"):
                cross_sheet_links += 1
            if cell.get("image"):
                image_cells += 1
            if cell.get("hyperlink"):
                hyperlink_cells += 1
            if cell.get("value") not in (None, ""):
                filled[cell["columnId"]] += 1

    # Attachments: sheet-level plus row-level
    sheet_atts = sheet.get("attachments", []) or []
    row_atts = []
    for row in rows:
        for a in row.get("attachments", []) or []:
            a["_rowNumber"] = row.get("rowNumber")
            row_atts.append(a)

    def att_summary(atts):
        return {
            "count": len(atts),
            "bytes": sum(a.get("sizeInKb", 0) or 0 for a in atts) * 1024,
            "by_type": dict(Counter(a.get("attachmentType") for a in atts)),
            "by_extension": dict(Counter(
                os.path.splitext(a.get("name", ""))[1].lower() or "(none)" for a in atts
            ).most_common(10)),
        }

    discussions = sheet.get("discussions", []) or []
    comment_count = sum(len(d.get("comments", []) or []) for d in discussions)

    # Automation rules (readable via API on supported plans)
    rules = safe_get(c, f"/sheets/{sheet_id}/automationrules")
    rule_list = rules.get("data", []) if isinstance(rules, dict) and "data" in rules else []
    rules_error = rules.get("_error") if isinstance(rules, dict) else None

    xrefs = sheet.get("crossSheetReferences", []) or []
    last_row_edit = max((r.get("modifiedAt", "") for r in rows), default="")

    # Heuristic classification to help triage
    guess = []
    if sheet.get("ganttEnabled") or sheet.get("dependenciesEnabled"):
        guess.append("schedule/project plan")
    if rule_list:
        guess.append("workflow (has automations)")
    if len(row_atts) > 0:
        guess.append("record-keeping (row attachments)")
    if picklists and not (sheet.get("ganttEnabled")):
        guess.append("tracker/database-like")
    if not guess:
        guess.append("simple list")

    return {
        "id": sheet_id,
        "name": sheet.get("name"),
        "permalink": sheet.get("permalink"),
        "owner": sheet.get("ownerId") or sheet.get("owner"),
        "access_level": sheet.get("accessLevel"),
        "created_at": sheet.get("createdAt"),
        "modified_at": sheet.get("modifiedAt"),
        "last_row_edit": last_row_edit,
        "row_count": len(rows),
        "column_count": len(columns),
        "columns": [
            {"title": col.get("title"), "type": col.get("type"),
             "primary": col.get("primary", False),
             "options": col.get("options"),
             "filled_rows": filled.get(col["id"], 0)}
            for col in columns
        ],
        "column_types": dict(col_types),
        "picklist_columns": picklists,
        "system_columns": sys_cols,
        "formula_cells": formula_cells,
        "cross_sheet_formula_refs": [x.get("name") for x in xrefs],
        "cross_sheet_cell_links": cross_sheet_links,
        "image_cells": image_cells,
        "hyperlink_cells": hyperlink_cells,
        "gantt_enabled": sheet.get("ganttEnabled"),
        "dependencies_enabled": sheet.get("dependenciesEnabled"),
        "resource_mgmt_enabled": sheet.get("resourceManagementEnabled"),
        "sheet_attachments": att_summary(sheet_atts),
        "row_attachments": att_summary(row_atts),
        "rows_with_attachments": len({a["_rowNumber"] for a in row_atts}),
        "discussion_threads": len(discussions),
        "comments": comment_count,
        "automation_rules": [
            {"name": r.get("name"), "enabled": r.get("enabled"),
             "action": (r.get("action") or {}).get("type"),
             "trigger": r.get("type") or r.get("trigger")}
            for r in rule_list
        ],
        "automation_rules_error": rules_error,
        "filters": len(sheet.get("filters", []) or []),
        "triage_guess": guess,
    }


def print_report(p):
    print("=" * 70)
    print(f"{p['name']}  (id {p['id']})")
    print("=" * 70)
    print(f"Rows: {p['row_count']}   Columns: {p['column_count']}   "
          f"Last row edit: {p['last_row_edit']}")
    print(f"Triage guess: {', '.join(p['triage_guess'])}")
    print(f"Column types: {p['column_types']}")
    if p["picklist_columns"]:
        print(f"Dropdown columns: {p['picklist_columns']}")
    print(f"Formula cells: {p['formula_cells']}   "
          f"Cross-sheet formula refs: {p['cross_sheet_formula_refs'] or 'none'}   "
          f"Cross-sheet cell links: {p['cross_sheet_cell_links']}")
    print(f"Image cells: {p['image_cells']}   Hyperlink cells: {p['hyperlink_cells']}")
    ra, sa = p["row_attachments"], p["sheet_attachments"]
    print(f"Row attachments: {ra['count']} across {p['rows_with_attachments']} rows "
          f"(~{ra['bytes'] / 1_048_576:.1f} MB) types={ra['by_type']} ext={ra['by_extension']}")
    print(f"Sheet attachments: {sa['count']} (~{sa['bytes'] / 1_048_576:.1f} MB)")
    print(f"Comment threads: {p['discussion_threads']}   Comments: {p['comments']}")
    if p["automation_rules_error"]:
        print(f"Automation rules: could not read ({p['automation_rules_error']})")
    else:
        print(f"Automation rules: {len(p['automation_rules'])}")
        for r in p["automation_rules"]:
            print(f"   - {r['name']} [{'on' if r['enabled'] else 'off'}] {r['action']}")
    print("Gantt/dependencies:", p["gantt_enabled"], "/", p["dependencies_enabled"])
    print("\nColumns:")
    for col in p["columns"]:
        flag = " (primary)" if col["primary"] else ""
        print(f"   {col['title']!r:40} {col['type']:14} filled={col['filled_rows']}{flag}")
    print("\nNote: forms, dashboards, and reports are separate objects; check them "
          "in the Smartsheet UI or the Reports/Sights endpoints.\n")


def write_inventory(sheets, path="inventory.csv"):
    fields = ["id", "name", "accessLevel", "createdAt", "modifiedAt", "permalink"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for s in sheets:
            w.writerow(s)
    print(f"Wrote {len(sheets)} sheets to {path}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="list all visible sheets to inventory.csv")
    ap.add_argument("--sheet", action="append", type=int, help="sheet ID to profile (repeatable)")
    ap.add_argument("--all", action="store_true", help="profile every visible sheet")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--out", default="profiles", help="folder for JSON profiles")
    args = ap.parse_args()

    token = os.environ.get("SMARTSHEET_TOKEN")
    if not token:
        sys.exit("Set SMARTSHEET_TOKEN first.")
    c = Client(token, args.base_url)

    ids = list(args.sheet or [])
    if args.list or args.all:
        sheets = list_sheets(c)
        write_inventory(sheets)
        if args.all:
            ids = [s["id"] for s in sheets]

    if not ids:
        if not args.list:
            ap.print_help()
        return

    os.makedirs(args.out, exist_ok=True)
    summary_rows = []
    for i, sid in enumerate(ids, 1):
        print(f"[{i}/{len(ids)}] profiling {sid}...", file=sys.stderr)
        p = profile_sheet(c, sid)
        if p is None:
            print(f"Sheet {sid} not found or not accessible.")
            continue
        with open(os.path.join(args.out, f"{sid}.json"), "w", encoding="utf-8") as f:
            json.dump(p, f, indent=2, default=str)
        if len(ids) <= 5:
            print_report(p)
        summary_rows.append({
            "id": p["id"], "name": p["name"], "rows": p["row_count"],
            "cols": p["column_count"], "last_row_edit": p["last_row_edit"],
            "row_attachments": p["row_attachments"]["count"],
            "attachment_mb": round(p["row_attachments"]["bytes"] / 1_048_576, 1),
            "image_cells": p["image_cells"], "comments": p["comments"],
            "automation_rules": len(p["automation_rules"]),
            "formula_cells": p["formula_cells"],
            "cross_sheet_refs": len(p["cross_sheet_formula_refs"]),
            "gantt": p["gantt_enabled"],
            "triage_guess": "; ".join(p["triage_guess"]),
        })

    if summary_rows:
        with open("profile_summary.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
            w.writeheader()
            w.writerows(summary_rows)
        print(f"\nWrote profile_summary.csv ({len(summary_rows)} sheets) "
              f"and per-sheet JSON in ./{args.out}/")


if __name__ == "__main__":
    main()
