"""Save a Smartsheet UI capture (Playwright tool output wrapped in @@START@@/@@END@@) as per-sheet JSON.

Captured object keys: title, automenu, wfN, wf (workflow manager innerText), cfraw, cf (rule lines),
connmenu, forms (role=group texts), errors.

Usage:
  python scripts\\ui_capture_save.py <tool_output_file> <sheet_id> <sheet_name> [--merge-forms-cf]
  python scripts\\ui_capture_save.py --error <sheet_id> <sheet_name> <message>
  python scripts\\ui_capture_save.py --summary
--merge-forms-cf only updates forms / conditional formatting of an existing JSON (keeps workflows).
Output: sample_export\\66900043\\ui_capture_<sheet_id>.json (gitignored)
"""
import json
import re
import sys
from pathlib import Path

OUT = Path("sample_export/66900043")


def load_capture(path):
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    m = re.search(r"@@START@@(.*?)@@END@@", raw, re.S)
    if not m:
        sys.exit("no markers")
    s = m.group(1)
    try:
        return json.loads(json.loads('"' + s + '"'))
    except Exception:
        return json.loads(s.replace('\\"', '"').replace("\\\\", "\\"))


def parse_workflows(wf_text):
    lines = [ln.strip() for ln in (wf_text or "").split("\n")]
    workflows, cur, i = [], None, 0

    def next_val(i):
        i += 1
        while i < len(lines) and not lines[i]:
            i += 1
        return i, (lines[i] if i < len(lines) else "")

    while i < len(lines):
        ln = lines[i]
        if ln == "Trigger:":
            j = i - 1
            while j >= 0 and not lines[j]:
                j -= 1
            k = j - 1
            while k >= 0 and not lines[k]:
                k -= 1
            status = lines[k] if k >= 0 and lines[k] in ("Inactive", "Unable to run") else "Active"
            cur = {"name": lines[j], "status": status, "trigger": "", "actions": "",
                   "recipients": "", "last_ran": "", "last_modified": ""}
            workflows.append(cur)
            i, cur["trigger"] = next_val(i)
        elif cur and ln == "Actions:":
            i, cur["actions"] = next_val(i)
        elif cur and ln == "Recipients:":
            i, cur["recipients"] = next_val(i)
        elif cur and ln.startswith("Last ran on"):
            cur["last_ran"] = ln[len("Last ran on "):]
        elif cur and ln.startswith("Last modified by"):
            cur["last_modified"] = ln[len("Last modified by "):]
        i += 1
    return workflows


def parse_forms(groups):
    forms = []
    for g in groups or []:
        m = re.match(r"(.*?)\s+(\d+)\s+submissions?\s*(Active|Inactive)?", g)
        if m:
            forms.append({"name": m.group(1), "submissions": int(m.group(2)),
                          "status": m.group(3) or "", "raw": g})
        else:
            forms.append({"name": g, "submissions": None, "status": "", "raw": g})
    return forms


def save(path, sheet_id, name, merge=False):
    obj = load_capture(path)
    dest = OUT / f"ui_capture_{sheet_id}.json"
    out = json.loads(dest.read_text(encoding="utf-8")) if merge and dest.exists() else {}
    out.update({"sheet_id": sheet_id, "sheet": name})
    if not merge:
        wfs = parse_workflows(obj.get("wf", ""))
        out.update({"workflow_menu_count": obj.get("wfN"), "workflow_count": len(wfs), "workflows": wfs})
    cf = obj.get("cf")
    out.update({
        "forms": parse_forms(obj.get("forms")),
        "conditional_formatting_rule_count": len(cf) if cf is not None else None,
        "conditional_formatting_rules": cf,
        "connections_menu": obj.get("connmenu"),
        "capture_errors": obj.get("errors", []),
    })
    if out.get("workflow_menu_count") not in (None, out.get("workflow_count")):
        out["capture_errors"].append(
            f"workflow menu count {out['workflow_menu_count']} != parsed {out['workflow_count']}")
    dest.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(sheet_id, name, "wf", out.get("workflow_count"), "cf", out["conditional_formatting_rule_count"],
          "forms", [(f["name"], f["submissions"], f["status"]) for f in out["forms"]], "errors", out["capture_errors"])


def save_error(sheet_id, name, msg):
    dest = OUT / f"ui_capture_{sheet_id}.json"
    dest.write_text(json.dumps({"sheet_id": sheet_id, "sheet": name, "error": msg}, indent=1), encoding="utf-8")


def summary():
    rows = []
    for p in sorted(OUT.glob("ui_capture_*.json")):
        if p.name == "ui_capture_summary.json":
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        st = {}
        for w in d.get("workflows") or []:
            st[w["status"]] = st.get(w["status"], 0) + 1
        forms = d.get("forms") or []
        rows.append({
            "sheet_id": d.get("sheet_id"), "sheet": d.get("sheet"),
            "workflows": d.get("workflow_count"), "workflow_status": st,
            "cf_rules": d.get("conditional_formatting_rule_count"),
            "forms": len(forms), "form_submissions": sum(f.get("submissions") or 0 for f in forms),
            "forms_detail": [f"{f['name']} ({f.get('submissions')}, {f.get('status')})" for f in forms],
            "data_shuttle_in_menu": any("data shuttle" in s.lower() for s in d.get("connections_menu") or []),
            "error": d.get("error") or "; ".join(d.get("capture_errors") or []) or None,
        })
    (OUT / "ui_capture_summary.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"{'sheet_id':<17} {'sheet':<42} {'wf':>3} {'status':<34} {'cf':>4} {'forms':<30} error")
    for r in rows:
        st = ", ".join(f"{k} {v}" for k, v in r["workflow_status"].items()) or "-"
        fd = "; ".join(r["forms_detail"]) or "0"
        print(f"{r['sheet_id']:<17} {str(r['sheet'])[:42]:<42} {str(r['workflows']):>3} {st:<34} "
              f"{str(r['cf_rules']):>4} {fd[:30]:<30} {r['error'] or ''}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "--summary":
        summary()
    elif a and a[0] == "--error":
        save_error(*a[1:4])
    else:
        save(a[0], a[1], a[2], merge="--merge-forms-cf" in a)
