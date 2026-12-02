"""Read-only (GET only): list every group and report which contain the given people.

Usage:
  set SMARTSHEET_TOKEN=...   (System Admin token; never commit it)
  python scripts/smartsheet_group_overlap.py
  python scripts/smartsheet_group_overlap.py --emails a@x.com b@x.com

Prints groups ranked by how many of the target people they contain. Writes
org_inventory/group_overlap.csv (gitignored).
"""
import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smartsheet_org_inventory import Client, log  # noqa: E402

BASE = "https://api.smartsheet.com/2.0"
DEFAULT = ["duane.buchanan@hdrinc.com", "hector.varela@hdrinc.com",
           "kaitlyn.humbert@hdrinc.com"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--emails", nargs="+", default=DEFAULT)
    ap.add_argument("--out", default="org_inventory/group_overlap.csv")
    a = ap.parse_args()
    token = os.environ.get("SMARTSHEET_TOKEN")
    if not token:
        sys.exit("Set SMARTSHEET_TOKEN first.")
    targets = [e.lower() for e in a.emails]
    c = Client(token, BASE)
    groups = c.get_all("/groups")
    if groups is None:
        sys.exit(f"Cannot list groups: {c.last_error}")
    log(f"{len(groups)} groups")

    rows = []
    for i, g in enumerate(groups, 1):
        d = c.get(f"/groups/{g['id']}")
        if d is None:
            log(f"  skip {g.get('name')}: {c.last_error}")
            rows.append({"group": g.get("name"), "id": g["id"], "owner": g.get("owner"),
                         "members": "", "matched": "", "matched_count": -1})
            continue
        members = {m.get("email", "").lower() for m in d.get("members", [])}
        hit = [t for t in targets if t in members]
        rows.append({"group": g.get("name"), "id": g["id"], "owner": g.get("owner"),
                     "members": len(members), "matched": "; ".join(hit),
                     "matched_count": len(hit)})
        if i % 10 == 0:
            log(f"  {i}/{len(groups)}")

    rows.sort(key=lambda r: (-r["matched_count"], r["members"] if r["members"] != "" else 0))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    full = [r for r in rows if r["matched_count"] == len(targets)]
    print(f"\nGroups containing all {len(targets)} people: {len(full)}")
    for r in full:
        print(f"  {r['group']} (id {r['id']}, {r['members']} members, owner {r['owner']})")
    part = [r for r in rows if 0 < r["matched_count"] < len(targets)]
    print(f"Groups containing some of them: {len(part)}")
    for r in part[:15]:
        print(f"  {r['matched_count']}/{len(targets)} {r['group']} ({r['members']} members): {r['matched']}")
    print(f"Full list: {a.out}")


if __name__ == "__main__":
    main()
