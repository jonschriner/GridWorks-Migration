"""Save conditional-formatting rule styles read from the CF dialog's per-row preview element.

The CF dialog row's preview (div[data-client-id^="120:"]) carries the rule's format as inline style
(background-color, color, font-weight, font-style, text-decoration), so no sub-dialog is needed.

Usage: python scripts\\ui_cf_styles_save.py <tool_output_file> <sheet_id>
Output: sample_export\\66900043\\ui_cf_styles_<sheet_id>.json (gitignored)
"""
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "sample_export" / "66900043"


def load(path):
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    m = re.search(r"@@START@@(.*?)@@END@@", raw, re.S)
    if not m:
        sys.exit("no markers")
    s = m.group(1)
    try:
        return json.loads(json.loads('"' + s + '"'))
    except Exception:
        return json.loads(s.replace('\\"', '"').replace("\\\\", "\\"))


def norm(t):
    return " ".join(str(t).split())


def main(path, sheet_id, rows=None):
    rows = rows if rows is not None else load(path)
    cap = OUT / f"ui_capture_{sheet_id}.json"
    rules = json.loads(cap.read_text(encoding="utf-8")).get("conditional_formatting_rules", []) if cap.exists() else []
    mismatches = []
    for r in rows:
        i = r["i"]
        ex = r.get("extra") or []
        tb = ex[1] if len(ex) > 1 else {}
        m = re.match(r"rgb\((\d+),\s*(\d+),\s*(\d+)", tb.get("bg") or "")
        r["task_bar_color"] = ("#" + "".join(f"{int(v):02X}" for v in m.groups())) \
            if tb.get("display") != "none" and m else None
        exp = rules[i] if i < len(rules) else None
        exp_txt = exp if isinstance(exp, str) else (exp or {}).get("rule", exp)
        got = norm(r["rule"])
        a, b = (norm(exp_txt or "").split(" then apply")[0], got.split(" then apply")[0])
        n = min(len(a), len(b), 80)
        ok = exp_txt is not None and n > 0 and a[:n] == b[:n]
        r["matches_capture"] = bool(ok)
        if not ok:
            mismatches.append(i)
    doc = {"sheet_id": sheet_id, "rule_count": len(rows), "capture_rule_count": len(rules),
           "source": "CF dialog row preview inline style; background #FFFFFF may mean 'no fill'; "
                     "task_bar_color = Gantt task-bar colour (null = not set)",
           "alignment_mismatches": mismatches, "styles": rows}
    f = OUT / f"ui_cf_styles_{sheet_id}.json"
    f.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{f.name}: {len(rows)} rules (capture {len(rules)}), mismatches {len(mismatches)} {mismatches[:10]}")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        # multi-sheet capture: {"<sheet_id>": [rows] | "error"}
        for sid, rows in load(sys.argv[1]).items():
            if isinstance(rows, list):
                main(None, sid, rows)
            else:
                print(sid, "ERROR", rows)
    else:
        main(sys.argv[1], sys.argv[2])
