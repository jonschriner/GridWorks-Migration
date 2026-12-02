"""Offline tests for ui_form_identity (run: python scripts\\test_ui_form_identity.py)."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_form_identity import enrich_definition, parse_rules, split_targets, _label_index  # noqa: E402

PARTS = ["No Logic Icon", "When", "Ticket Type", "is", "Drawing Request", "then", "show",
         "HEADING, Drawing Count, Project Name, Number, HEADING", "Expand Kebab Menu", "Edit Rule", "Delete Rule",
         "When", "Ticket Type", "is not blank", "and", "Phase", "is", "A", "then", "hide", "Phase"]


def defn():
    f = lambda i, label, **k: {"index": i, "label": label, "kind": ["single-select"], "input": [], **k}
    return {"fields": [
        f(0, "Ticket Type", has_logic=True, logic_rules=[{"parts": PARTS}]),
        f(1, "", heading="HEADING", kind=["heading_title"]),
        f(2, "Drawing Count"),
        f(3, "Project Name, Number"),
        f(4, "", is_divider=True, kind=[]),
        f(5, "", heading="HEADING", kind=["heading_title"]),
        f(6, "Phase", column_name="Phase Col"),
    ]}


def main():
    d = defn()
    cols = [{"id": 11, "title": "Drawing Count"}, {"id": 12, "title": "Phase Col"}, {"id": 13, "title": "Project Name, Number"}]
    enrich_definition(d, cols)
    fl = d["fields"]
    assert [x["layout_id"] for x in fl if x["layout_type"]] == ["s0:heading:1", "s1:divider:1", "s1:heading:2"]
    assert fl[2]["column_id"] == 11 and fl[6]["column_id"] == 12 and fl[3]["column_id"] == 13
    clauses = fl[0]["logic_rules"][0]["structured"]
    assert len(clauses) == 2
    c0 = clauses[0]
    assert c0["conditions"][0]["source"]["identity"]["index"] == 0
    # comma-containing label stays one target; repeated HEADING stays an explicit multi-candidate entry
    assert [t["label"] for t in c0["targets"]] == ["HEADING", "Drawing Count", "Project Name, Number", "HEADING"]
    assert len(c0["targets"][0]["candidates"]) == 2 and c0["targets"][1]["identity"]["column_id"] == 11
    assert clauses[1]["match"] == "all" and len(clauses[1]["conditions"]) == 2 and clauses[1]["action"] == "hide"
    assert parse_rules(["When", "X"])[0]["error"] == "malformed_clause"
    assert split_targets("nope", _label_index(fl))[0] is None
    again = copy.deepcopy(d)
    enrich_definition(again, cols)
    assert json.dumps(again, sort_keys=True) == json.dumps(d, sort_keys=True), "not idempotent"
    print("ok")


if __name__ == "__main__":
    main()
