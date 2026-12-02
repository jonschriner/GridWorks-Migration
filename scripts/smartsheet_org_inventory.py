#!/usr/bin/env python3
"""
Plan-wide Smartsheet inventory for System Admins. READ-ONLY: this script only
ever sends GET requests.

Put this file next to smartsheet_explore.py (the profiler) and run the steps
in order:

  export SMARTSHEET_TOKEN="your-system-admin-token"

  # STEP 1 - quick org-wide count (a few API calls, minutes)
  python smartsheet_org_inventory.py count --months 12 24

  # STEP 2a - find every sheet, report, and dashboard by impersonating each
  #           user (Assume-User), then reconcile against the org-wide list
  python smartsheet_org_inventory.py discover

  # STEP 2b - profile reachable sheets in org_sheets.csv, impersonating a user
  #           who can access them (resumable; safe to stop and rerun)
  python smartsheet_org_inventory.py profile --active-months 24

Outputs (in ./org_inventory by default):
  org_sheets.csv           every sheet in the org, with active flags
  users_scan.csv           per-user discovery results and errors
  discovered_assets.csv    every sheet/report/dashboard found, with owner
                           and the user to impersonate when reading it
  unreachable_sheets.csv   org sheets no user could reach (needs follow-up)
  profiles/<id>.json       one profile per sheet
  profile_summary_org.csv  one row per profiled sheet

Before running: get sign-off from security / IT governance for using
Assume-User, and treat the outputs as sensitive (they list every sheet name
in the organization, including HR sheets).
"""
import argparse
import csv
import datetime as dt
import glob
import json
import os
import sys
import time
import urllib.parse

import requests

DEFAULT_BASE = "https://api.smartsheet.com/2.0"
MIN_INTERVAL = 0.22  # ~270 requests/min, under Smartsheet's 300/min limit

# Best access level first: used to pick which user to impersonate for reads
ACCESS_RANK = {"OWNER": 0, "ADMIN": 1, "EDITOR_SHARE": 2, "EDITOR": 3, "COMMENTER": 4, "VIEWER": 5}

ASSET_ENDPOINTS = [("sheet", "/sheets"), ("report", "/reports"), ("dashboard", "/sights")]


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# HTTP client (GET only)
# --------------------------------------------------------------------------
class Client:
    def __init__(self, token, base_url):
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"
        self._last = 0.0
        self.last_error = None

    def _throttle(self):
        wait = MIN_INTERVAL - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def get(self, path, params=None, assume_user=None, retries=6):
        """GET a path. Returns parsed JSON, or None on 4xx (no access, not
        found, impersonation refused). The reason is kept in self.last_error."""
        url = f"{self.base}{path}"
        headers = {}
        if assume_user:
            headers["Assume-User"] = urllib.parse.quote(assume_user, safe="")
        self.last_error = None
        for attempt in range(retries):
            self._throttle()
            try:
                r = self.s.get(url, params=params, headers=headers, timeout=120)
            except requests.RequestException as e:
                wait = min(2 ** attempt * 5, 120)
                log(f"  ...network error ({e.__class__.__name__}), retrying in {wait}s")
                time.sleep(wait)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                wait = min(2 ** attempt * 5, 120)
                log(f"  ...HTTP {r.status_code}, retrying in {wait}s")
                time.sleep(wait)
                continue
            if 400 <= r.status_code < 500:
                self.last_error = f"HTTP {r.status_code}: {r.text[:200]}"
                return None
            return r.json()
        raise RuntimeError(f"Gave up on {url} after {retries} attempts")

    def get_all(self, path, params=None, assume_user=None):
        """Fetch every page of a list endpoint. Returns None on 4xx."""
        params = dict(params or {})
        org_sheets = path == "/users/sheets"
        if not org_sheets:
            params["pageSize"] = 1000
        page, items = 1, []
        while True:
            if not org_sheets or page > 1:
                params["page"] = page
            data = self.get(path, params, assume_user=assume_user)
            if data is None:
                return None
            batch = data.get("data", [])
            items.extend(batch)
            total_pages = data.get("totalPages")
            # Org sheets uses -1 for an unknown total and ends with an empty page.
            if not batch or (total_pages != -1 and page >= (total_pages or 1)):
                return items
            page += 1

    def as_user(self, email):
        """A client view that impersonates one user. It exposes the same
        get(path, params) signature smartsheet_explore.profile_sheet expects."""
        parent = self

        class _AsUser:
            def get(self, path, params=None, retries=6):
                return parent.get(path, params, assume_user=email, retries=retries)

        return _AsUser()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def iso_months_ago(months):
    d = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=round(months * 30.44))
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# --------------------------------------------------------------------------
# STEP 1: org-wide count
# --------------------------------------------------------------------------
def cmd_count(c, out, months):
    log("Listing every sheet in the organization (GET /users/sheets)...")
    sheets = c.get_all("/users/sheets")
    if sheets is None:
        sys.exit(f"GET /users/sheets failed ({c.last_error}).")

    active = {}
    for m in months:
        since = iso_months_ago(m)
        log(f"Listing sheets modified since {since} ({m} months)...")
        recent = c.get_all("/users/sheets", {"modifiedSince": since})
        if recent is None:
            sys.exit(f"modifiedSince query failed ({c.last_error}).")
        active[m] = {s["id"] for s in recent}

    rows = []
    for s in sheets:
        row = {"id": s["id"], "name": s.get("name", ""),
               "modifiedAt": s.get("modifiedAt", ""), "createdAt": s.get("createdAt", "")}
        for m in months:
            row[f"active_{m}m"] = "Y" if s["id"] in active[m] else ""
        rows.append(row)
    fields = ["id", "name", "modifiedAt", "createdAt"] + [f"active_{m}m" for m in months]
    write_csv(os.path.join(out, "org_sheets.csv"), rows, fields)

    print(f"\nSheets in the organization: {len(sheets):,}")
    for m in months:
        n = len(active[m])
        pct = 100 * n / len(sheets) if sheets else 0
        print(f"  Modified in the last {m} months: {n:,} ({pct:.0f}%)  "
              f"-> not modified: {len(sheets) - n:,}")
    print(f"\nWrote {os.path.join(out, 'org_sheets.csv')}")


# --------------------------------------------------------------------------
# STEP 2a: discovery by impersonation + reconciliation
# --------------------------------------------------------------------------
def cmd_discover(c, out, include_inactive_users):
    state_path = os.path.join(out, "discover_state.json")
    if os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
        log(f"Resuming discovery: {len(state['done'])} users already scanned.")
    else:
        state = {"done": [], "assets": {}, "user_rows": []}

    log("Listing users (GET /users)...")
    users = c.get_all("/users")
    if users is None:
        sys.exit(f"Could not list users ({c.last_error}).")
    if not include_inactive_users:
        users = [u for u in users if u.get("status", "ACTIVE") == "ACTIVE"]
    log(f"{len(users)} users to scan.")

    done = set(state["done"])
    for i, u in enumerate(users, 1):
        email = u.get("email")
        if not email or email in done:
            continue
        log(f"[{i}/{len(users)}] {email}")
        urow = {"email": email, "status": u.get("status", ""), "error": ""}
        for kind, path in ASSET_ENDPOINTS:
            items = c.get_all(path, {"includeAll": "true"}, assume_user=email)
            if items is None:
                urow[f"{kind}s"] = ""
                urow["error"] = (urow["error"] + f" {kind}s: {c.last_error}").strip()
                continue
            urow[f"{kind}s"] = len(items)
            for it in items:
                key = f"{kind}:{it['id']}"
                level = it.get("accessLevel", "")
                a = state["assets"].get(key)
                if a is None:
                    a = {"type": kind, "id": it["id"], "name": it.get("name", ""),
                         "owner": "", "access_user": email, "access_level": level,
                         "seen_by": 0, "modifiedAt": it.get("modifiedAt", ""),
                         "permalink": it.get("permalink", "")}
                    state["assets"][key] = a
                elif ACCESS_RANK.get(level, 9) < ACCESS_RANK.get(a["access_level"], 9):
                    a["access_user"], a["access_level"] = email, level
                if level == "OWNER":
                    a["owner"] = email
                a["seen_by"] += 1
        state["user_rows"].append(urow)
        state["done"].append(email)
        done.add(email)
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f)

    # outputs
    assets = sorted(state["assets"].values(), key=lambda a: (a["type"], a["name"].lower()))
    write_csv(os.path.join(out, "discovered_assets.csv"), assets,
              ["type", "id", "name", "owner", "access_user", "access_level",
               "seen_by", "modifiedAt", "permalink"])
    write_csv(os.path.join(out, "users_scan.csv"), state["user_rows"],
              ["email", "status", "sheets", "reports", "dashboards", "error"])

    counts = {k: sum(1 for a in assets if a["type"] == k) for k, _ in ASSET_ENDPOINTS}
    print("\nDiscovered by impersonation:")
    for k, n in counts.items():
        print(f"  {k}s: {n:,}")
    failed = [r for r in state["user_rows"] if r["error"]]
    if failed:
        print(f"  Users with errors (see users_scan.csv): {len(failed)}")

    # reconcile sheets against the org-wide list from step 1
    org = read_csv(os.path.join(out, "org_sheets.csv"))
    if not org:
        print("\nNo org_sheets.csv found; run the 'count' step first to reconcile.")
        return
    found = {str(a["id"]) for a in assets if a["type"] == "sheet"}
    missing = [r for r in org if str(r["id"]) not in found]
    write_csv(os.path.join(out, "unreachable_sheets.csv"), missing, list(org[0].keys()))
    print(f"\nOrg sheets: {len(org):,}  reachable: {len(org) - len(missing):,}  "
          f"unreachable: {len(missing):,}")
    if missing:
        print("  Unreachable sheets are listed in unreachable_sheets.csv. Common causes: owner\n"
              "  is a Contributor or deactivated user, so impersonation returns nothing.\n"
              "  Resolve via ownership transfer or Smartsheet support.")


# --------------------------------------------------------------------------
# STEP 2b: profile reachable sheets in the plan baseline
# --------------------------------------------------------------------------
def summary_row(p, asset, active_flags):
    return {
        "id": p["id"], "name": p["name"], "owner": asset.get("owner", ""),
        "access_user": asset.get("access_user", ""), "modified_at": p.get("modified_at", ""),
        **active_flags,
        "rows": p["row_count"], "cols": p["column_count"],
        "last_row_edit": p["last_row_edit"],
        "row_attachments": p["row_attachments"]["count"],
        "attachment_mb": round(p["row_attachments"]["bytes"] / 1_048_576, 1),
        "sheet_attachments": p["sheet_attachments"]["count"],
        "image_cells": p["image_cells"], "comments": p["comments"],
        "automation_rules": len(p["automation_rules"]),
        "formula_cells": p["formula_cells"],
        "cross_sheet_refs": len(p["cross_sheet_formula_refs"]),
        "gantt": p["gantt_enabled"],
        "triage_guess": "; ".join(p["triage_guess"]),
    }


def cmd_profile(c, out, active_months, limit):
    try:
        from smartsheet_explore import profile_sheet
    except ImportError:
        sys.exit("smartsheet_explore.py must be in the same folder (it provides profile_sheet).")

    assets = [a for a in read_csv(os.path.join(out, "discovered_assets.csv")) if a["type"] == "sheet"]
    if not assets:
        sys.exit("No discovered_assets.csv found; run the 'discover' step first.")

    org = {r["id"]: r for r in read_csv(os.path.join(out, "org_sheets.csv"))}
    if not org:
        sys.exit("org_sheets.csv is missing or empty; provide the verified plan baseline before profiling.")
    by_id = {a["id"]: a for a in assets}
    assets = [a for a in assets if a["id"] in org]
    log(f"{len(assets):,} discovered sheets match the plan baseline; "
        f"excluded {len(by_id) - len(assets):,} outside the baseline.")
    flag_cols = [k for k in next(iter(org.values())) if k.startswith("active_")]
    if active_months:
        col = f"active_{active_months}m"
        if col not in flag_cols:
            sys.exit(f"org_sheets.csv has no {col} column; rerun 'count' with --months {active_months}.")
        assets = [a for a in assets if org.get(a["id"], {}).get(col) == "Y"]
        log(f"Profiling only sheets modified in the last {active_months} months: {len(assets):,}")

    pdir = os.path.join(out, "profiles")
    os.makedirs(pdir, exist_ok=True)
    todo = [a for a in assets if not os.path.exists(os.path.join(pdir, f"{a['id']}.json"))]
    already_profiled = len(assets) - len(todo)
    if limit is not None:
        todo = todo[:limit]
    log(f"{already_profiled:,} already profiled; {len(todo):,} queued this run.")

    failures = []
    for i, a in enumerate(todo, 1):
        log(f"[{i}/{len(todo)}] {a['name']} (as {a['access_user']})")
        p = profile_sheet(c.as_user(a["access_user"]), int(a["id"]))
        if p is None:
            failures.append({**a, "error": c.last_error or "not accessible"})
            continue
        p["modified_at"] = a.get("modifiedAt") or org.get(a["id"], {}).get("modifiedAt", "")
        with open(os.path.join(pdir, f"{a['id']}.json"), "w", encoding="utf-8") as f:
            json.dump(p, f, indent=2, default=str)

    # Keep previously saved in-plan profiles even when a run uses an activity filter.
    rows = []
    for fp in sorted(glob.glob(os.path.join(pdir, "*.json"))):
        if os.path.splitext(os.path.basename(fp))[0] not in org:
            continue
        with open(fp, encoding="utf-8") as f:
            p = json.load(f)
        sid = str(p["id"])
        if sid not in org:
            continue
        flags = {k: org.get(sid, {}).get(k, "") for k in flag_cols}
        rows.append(summary_row(p, by_id.get(sid, {}), flags))
    fields = [
        "id", "name", "owner", "access_user", "modified_at", *flag_cols,
        "rows", "cols", "last_row_edit", "row_attachments", "attachment_mb",
        "sheet_attachments", "image_cells", "comments", "automation_rules",
        "formula_cells", "cross_sheet_refs", "gantt", "triage_guess",
    ]
    write_csv(os.path.join(out, "profile_summary_org.csv"), rows, fields)
    if failures:
        write_csv(os.path.join(out, "profile_failures.csv"), failures,
                  list(failures[0].keys()))

    total_mb = sum(r["attachment_mb"] for r in rows)
    print(f"\nProfiled sheets: {len(rows):,}   failures this run: {len(failures):,}")
    print(f"Row attachments across profiled sheets: ~{total_mb / 1024:.1f} GB")
    print(f"Wrote {os.path.join(out, 'profile_summary_org.csv')}")


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=DEFAULT_BASE,
                    help="EU: https://api.smartsheet.eu/2.0  Gov: https://api.smartsheetgov.com/2.0")
    ap.add_argument("--out", default="org_inventory", help="output folder")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("count", help="STEP 1: org-wide sheet count with activity split")
    p1.add_argument("--months", type=int, nargs="+", default=[12, 24],
                    help="activity windows in months (default: 12 24)")

    p2 = sub.add_parser("discover", help="STEP 2a: find all assets via Assume-User, then reconcile")
    p2.add_argument("--include-inactive-users", action="store_true",
                    help="also try users whose status is not ACTIVE")

    p3 = sub.add_parser("profile", help="STEP 2b: profile reachable sheets in the plan baseline (resumable)")
    p3.add_argument("--active-months", type=int,
                    help="only profile sheets active in this window (must match a 'count' window)")
    p3.add_argument("--limit", type=int, help="profile at most N sheets this run (for testing)")

    args = ap.parse_args()
    token = os.environ.get("SMARTSHEET_TOKEN")
    if not token:
        sys.exit("Set SMARTSHEET_TOKEN first (System Admin token).")
    os.makedirs(args.out, exist_ok=True)
    c = Client(token, args.base_url)

    if args.cmd == "count":
        cmd_count(c, args.out, args.months)
    elif args.cmd == "discover":
        cmd_discover(c, args.out, args.include_inactive_users)
    elif args.cmd == "profile":
        cmd_profile(c, args.out, args.active_months, args.limit)


if __name__ == "__main__":
    main()
