"""Read-only (GET only) export of a sample workspace's sheets as raw JSON.

Usage:
  set SMARTSHEET_TOKEN=...   (System Admin token; never commit it)
  python scripts/smartsheet_sample_export.py --workspace-id 76756696
Run from the project root (needs org_inventory/ and the Admin Center export zip).

Writes sample_export/<workspace_id>/ (gitignored: client project data):
  sheets/<id>.json        full sheet incl. formulas, formats, hierarchy, attachments, discussions
  automation/<id>.json    automation rules list plus per-rule detail (when the API allows)
  summary/<id>.json       sheet summary fields
  sharing/<id>.json       sharing list
  manifest.csv            what was captured per sheet and what the API refused
"""
import argparse
import csv
import glob
import io
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smartsheet_org_inventory import Client, log  # noqa: E402

BASE = "https://api.smartsheet.com/2.0"
SHEET_INCLUDE = ("attachments,discussions,crossSheetReferences,filters,format,"
                 "ganttConfig,objectValue,ownerInfo,columnType,rowPermalink")


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace-id", required=True)
    ap.add_argument("--out", default="sample_export")
    a = ap.parse_args()
    token = os.environ.get("SMARTSHEET_TOKEN")
    if not token:
        sys.exit("Set SMARTSHEET_TOKEN first.")
    c = Client(token, BASE)

    # The token owner cannot see most workspaces, so sheet membership comes from
    # the Admin Center export and each sheet is read as a user who has access.
    sheets = {}
    with open("org_inventory/profile_summary_org.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            sheets[r["id"]] = r
    with zipfile.ZipFile(glob.glob("smartsheet_sheet_access_summary*.zip")[0]) as z:
        with z.open("Access.csv") as f:
            rows = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
            ids = sorted({r["Item ID"] for r in rows
                          if r["Type"] == "Sheet" and r["Workspace ID"] == a.workspace_id})
    log(f"Workspace {a.workspace_id}: {len(ids)} sheets")
    base = os.path.join(a.out, a.workspace_id)

    manifest = []
    for n, sid in enumerate(ids, 1):
        user = (sheets.get(sid) or {}).get("access_user") or None
        cl = c.as_user(user) if user else c
        row = {"sheet_id": sid, "access_user": user or ""}
        sh = cl.get(f"/sheets/{sid}", {"include": SHEET_INCLUDE})
        row["sheet"] = "ok" if sh else f"fail: {c.last_error}"
        if sh:
            save(os.path.join(base, "sheets", f"{sid}.json"), sh)
            row["name"] = sh.get("name")
            row["rows"] = len(sh.get("rows", []))
        sm = cl.get(f"/sheets/{sid}/summary")
        row["summary"] = "ok" if sm else "none"
        if sm:
            save(os.path.join(base, "summary", f"{sid}.json"), sm)
        sg = cl.get(f"/sheets/{sid}/shares", {"includeAll": "true"})
        row["sharing"] = "ok" if sg else "none"
        if sg:
            save(os.path.join(base, "sharing", f"{sid}.json"), sg)
        ar = cl.get(f"/sheets/{sid}/automationrules")
        details, err = [], 0
        for rule in (ar or {}).get("data", []):
            d = cl.get(f"/sheets/{sid}/automationrules/{rule['id']}")
            if d:
                details.append(d)
            else:
                err += 1
                details.append({"id": rule["id"], "name": rule.get("name"),
                                "enabled": rule.get("enabled"), "detail_error": c.last_error})
        row["automation_rules"] = len((ar or {}).get("data", []))
        row["automation_detail_unavailable"] = err
        if ar:
            save(os.path.join(base, "automation", f"{sid}.json"), {"list": ar, "details": details})
        manifest.append(row)
        log(f"[{n}/{len(ids)}] {sid} {row.get('name', '')}")

    fields = ["sheet_id", "name", "access_user", "rows", "sheet", "summary", "sharing",
              "automation_rules", "automation_detail_unavailable"]
    with open(os.path.join(base, "manifest.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(manifest)
    log(f"Done. Output in {base}")


if __name__ == "__main__":
    main()
