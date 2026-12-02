"""Patch truncated conditional-formatting rules in a ui_capture_<sheet>.json
with the full target-column list read from the UI's "Select what to format" dialog.

Usage: python scripts\\ui_cf_resolve_save.py <sheet_id> <resolved.json>
resolved.json: list of {"rule": <truncated text>, "cols": [..]} (from the Playwright loop;
the file may also be the raw tool output containing @@START@@{...}@@END@@ with an "out" list).
"""
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "sample_export" / "66900043"


def load_resolved(path):
    text = Path(path).read_text(encoding="utf-8")
    m = re.search(r"@@START@@(.*?)@@END@@", text, re.S)
    if m:
        raw = m.group(1)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = json.loads(raw.replace('\\"', '"').replace("\\\\", "\\"))
        return data["out"] if isinstance(data, dict) else data
    return json.loads(text)


def main(sheet_id, resolved_path):
    f = OUT / f"ui_capture_{sheet_id}.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    resolved = [r for r in load_resolved(resolved_path) if r.get("cols")]
    rules = d["conditional_formatting_rules"]
    fixed = 0
    for i, rule in enumerate(rules):
        if not isinstance(rule, str) or not re.search(r"\.\.\.\s*$", rule):
            continue
        norm = " ".join(rule.split())
        for r in resolved:
            if r.get("i") == i or " ".join(r["rule"].split()) == norm:
                head = re.sub(r"\s*to the .*$", "", rule)
                rules[i] = {
                    "rule": f"{head} to the columns: {', '.join(r['cols'])}",
                    "format_columns": r["cols"],
                    "was_truncated": True,
                }
                fixed += 1
                break
    d["cf_truncated_resolved"] = fixed
    d["cf_truncated_remaining"] = sum(
        1 for r in rules if isinstance(r, str) and re.search(r"\.\.\.\s*$", r)
    )
    f.write_text(json.dumps(d, indent=2), encoding="utf-8")
    print(sheet_id, "fixed", fixed, "remaining", d["cf_truncated_remaining"])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
