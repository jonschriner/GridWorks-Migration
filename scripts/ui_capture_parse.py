"""Parse a Playwright UI-capture tool output file (between @@START@@/@@END@@) and save per-sheet JSON.

Usage: python scripts\\ui_capture_parse.py <tool_output_file> <sheet_id> <sheet_name>
Output: sample_export\\66900043\\ui_capture_<sheet_id>.json (gitignored)
"""
import json
import re
import sys
from pathlib import Path


def main(path, sheet_id, name):
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    m = re.search(r"@@START@@(.*?)@@END@@", raw, re.S)
    if not m:
        sys.exit("no markers")
    s = m.group(1)
    # Result is a JSON-encoded string containing the JSON; decode twice if needed
    obj = json.loads(s.replace('\\"', '"').replace("\\\\", "\\")) if s.startswith("{\\") else json.loads(s)
    wf_text = obj.get("wf", "")
    workflows = []
    blocks = re.split(r"\n(?=(?:Inactive|Unable to run|Active)?\n?[^\n]*\nTrigger:)", wf_text)
    lines = [ln.strip() for ln in wf_text.split("\n")]
    i = 0
    cur = None
    while i < len(lines):
        ln = lines[i]
        if ln == "Trigger:":
            title = ""
            status = "Active"
            j = i - 1
            while j >= 0 and not lines[j]:
                j -= 1
            title = lines[j]
            k = j - 1
            while k >= 0 and not lines[k]:
                k -= 1
            if k >= 0 and lines[k] in ("Inactive", "Unable to run"):
                status = lines[k]
            cur = {"name": title, "status": status, "trigger": "", "actions": "", "recipients": "", "last_ran": "", "last_modified": ""}
            workflows.append(cur)
            i += 1
            while i < len(lines) and not lines[i]:
                i += 1
            cur["trigger"] = lines[i]
        elif cur and ln == "Actions:":
            i += 1
            while not lines[i]:
                i += 1
            cur["actions"] = lines[i]
        elif cur and ln == "Recipients:":
            i += 1
            while not lines[i]:
                i += 1
            cur["recipients"] = lines[i]
        elif cur and ln.startswith("Last ran on"):
            cur["last_ran"] = ln[len("Last ran on "):]
        elif cur and ln.startswith("Last modified by"):
            cur["last_modified"] = ln[len("Last modified by "):]
        i += 1
    forms = obj.get("forms") or []
    cf = obj.get("cf") or []
    out = {
        "sheet_id": sheet_id,
        "sheet": name,
        "workflow_count": len(workflows),
        "workflows": workflows,
        "forms": forms,
        "conditional_formatting_rule_count": len(cf),
        "conditional_formatting_rules": cf,
    }
    dest = Path("sample_export/66900043") / f"ui_capture_{sheet_id}.json"
    dest.write_text(json.dumps(out, indent=1), encoding="utf-8")
    st = {}
    for w in workflows:
        st[w["status"]] = st.get(w["status"], 0) + 1
    print(sheet_id, name, "workflows", len(workflows), st, "forms", len(forms), "cf", len(cf))


if __name__ == "__main__":
    main(*sys.argv[1:4])
