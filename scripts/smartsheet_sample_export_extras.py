"""Read-only (GET only) second pass for a sample workspace: everything the first export skipped.

Usage (from the project root, SMARTSHEET_TOKEN set, same inputs as smartsheet_sample_export.py):
  python scripts/smartsheet_sample_export_extras.py --workspace-id 66900043 [--download] [--max-mb 50]

Adds under sample_export/<workspace_id>/ (gitignored):
  workspace.json          folder/sheet/report/dashboard tree + workspace shares
  filters/<sheet>.json    saved filters
  publish/<sheet>.json    publish status (public/editable links, iCal)
  updaterequests/<sheet>.json, sentupdaterequests/<sheet>.json
  attachments/<sheet>.json  attachment metadata (all levels); with --download the files go to
                            attachments/files/<sheet>/<attachment_id>_<name>
  reports/<id>.json       report definition (columns, filters, sort, scope) and rows
  dashboards/<id>.json    dashboard widgets (sights)
  extras_manifest.csv     what was captured / refused
"""
import argparse
import csv
import glob
import io
import os
import re
import sys
import zipfile

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smartsheet_org_inventory import Client, log  # noqa: E402
from smartsheet_sample_export import save, BASE  # noqa: E402


def safe(name):
    return re.sub(r'[<>:"/\\|?*]+', "_", name)[:80]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace-id", required=True)
    ap.add_argument("--out", default="sample_export")
    ap.add_argument("--download", action="store_true", help="download attachment files")
    ap.add_argument("--max-mb", type=float, default=50)
    a = ap.parse_args()
    token = os.environ.get("SMARTSHEET_TOKEN")
    if not token:
        sys.exit("Set SMARTSHEET_TOKEN first.")
    c = Client(token, BASE)
    base = os.path.join(a.out, a.workspace_id)

    users = {}
    with open("org_inventory/profile_summary_org.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            users[r["id"]] = r.get("access_user") or None
    with zipfile.ZipFile(glob.glob("smartsheet_sheet_access_summary*.zip")[0]) as z:
        with z.open("Access.csv") as f:
            acc = [r for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
                   if r["Workspace ID"] == a.workspace_id]
    by_type = {}
    for r in acc:
        by_type.setdefault(r["Type"], set()).add(r["Item ID"])
    sheet_ids = sorted(by_type.get("Sheet", []))
    candidates = sorted({u for s in sheet_ids if (u := users.get(s))})
    log(f"types: { {k: len(v) for k, v in by_type.items()} }; candidate users: {len(candidates)}")

    def get_any(path, params=None):
        for u in candidates:
            d = c.as_user(u).get(path, params)
            if d is not None:
                return d, u
        return None, None

    manifest = []

    ws, u = get_any(f"/workspaces/{a.workspace_id}", {"loadAll": "true"})
    if ws:
        sh, _ = get_any(f"/workspaces/{a.workspace_id}/shares", {"includeAll": "true"})
        ws["shares"] = (sh or {}).get("data")
        save(os.path.join(base, "workspace.json"), ws)
    manifest.append({"item": "workspace", "id": a.workspace_id, "status": "ok" if ws else c.last_error})

    for n, sid in enumerate(sheet_ids, 1):
        cl = c.as_user(users[sid]) if users.get(sid) else c
        for folder, path, params in (
            ("filters", f"/sheets/{sid}/filters", {"includeAll": "true"}),
            ("publish", f"/sheets/{sid}/publish", None),
            ("updaterequests", f"/sheets/{sid}/updaterequests", {"includeAll": "true"}),
            ("sentupdaterequests", f"/sheets/{sid}/sentupdaterequests", {"includeAll": "true"}),
            ("attachments", f"/sheets/{sid}/attachments", {"includeAll": "true"}),
            ("discussions", f"/sheets/{sid}/discussions", {"includeAll": "true", "include": "comments"}),
        ):
            d = cl.get(path, params)
            manifest.append({"item": f"{folder}/{sid}", "id": sid, "status": "ok" if d else c.last_error})
            if not d:
                continue
            if folder == "attachments":
                for att in d.get("data", []):
                    full = cl.get(f"/sheets/{sid}/attachments/{att['id']}")
                    if full:
                        att.update(full)
                if a.download:
                    for att in d.get("data", []):
                        url, size = att.get("url"), att.get("sizeInKb") or 0
                        if att.get("attachmentType") != "FILE" or not url or size > a.max_mb * 1024:
                            att["downloaded"] = False
                            continue
                        dest = os.path.join(base, "attachments", "files", str(sid),
                                            f"{att['id']}_{safe(att.get('name', 'file'))}")
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        for attempt in (1, 2):
                            # presigned URLs expire in ~2 min; refresh right before downloading
                            fresh = cl.get(f"/sheets/{sid}/attachments/{att['id']}")
                            if fresh and fresh.get("url"):
                                url = fresh["url"]
                            try:
                                with requests.get(url, stream=True, timeout=300) as r:
                                    r.raise_for_status()
                                    with open(dest, "wb") as fh:
                                        for chunk in r.iter_content(1 << 20):
                                            fh.write(chunk)
                                att["downloaded"] = os.path.relpath(dest, base)
                                att.pop("download_error", None)
                                break
                            except requests.RequestException as e:
                                att["downloaded"] = False
                                att["download_error"] = str(e)[:100]
            save(os.path.join(base, folder, f"{sid}.json"), d)
        log(f"[{n}/{len(sheet_ids)}] {sid}")

    for typ, endpoint, folder, params in (
        ("Report", "reports", "reports", {"pageSize": 5000}),
        ("Dashboard", "sights", "dashboards", {"objectValue": "true"}),
    ):
        for iid in sorted(by_type.get(typ, [])):
            d, _ = get_any(f"/{endpoint}/{iid}", params)
            manifest.append({"item": f"{folder}/{iid}", "id": iid, "status": "ok" if d else c.last_error})
            if d:
                save(os.path.join(base, folder, f"{iid}.json"), d)
            log(f"{folder} {iid}: {'ok' if d else 'fail'}")

    with open(os.path.join(base, "extras_manifest.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["item", "id", "status"])
        w.writeheader()
        w.writerows(manifest)
    log(f"Done. Output in {base}")


if __name__ == "__main__":
    main()
