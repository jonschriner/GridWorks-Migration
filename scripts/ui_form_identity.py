"""Pure (browser-free) helpers that give captured Smartsheet form fields and logic rules stable identities.

Used by ui_extract.py at capture time and by `ui_extract.py enrich` to upgrade existing captures offline.

Added to every field of form_definitions[].fields[]:
  uid, layout_type ('Divider'|'Heading'|'File Upload'|None), layout_id, section, occurrence,
  column_label / column_name (Details panel "Column" control, when captured), column_id (matched against the
  sheet export or read from the DOM/React props), contact {multi, column_id, column_name} for contact fields.
Added to every logic rule record: structured = [{match, action, conditions[], targets[]}] where each condition
carries a `source` identity and each target is a separate entry with an identity (or `candidates` when the
label is not unique, e.g. repeated "HEADING" targets).
"""
import re

CHROME = {"no logic icon", "empty logic icon", "add logic", "learn more", "expand kebab menu",
          "edit rule", "delete rule", "add", "logic"}
BLANK_OPS = ("is blank", "is not blank")
EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def key(s):
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def _kinds(f):
    k = f.get("kind")
    return [k] if isinstance(k, str) else list(k or [])


def layout_type(f):
    kinds = _kinds(f)
    if f.get("is_divider"):
        return "Divider"
    if f.get("heading") or any(x in ("heading_title", "heading_description") for x in kinds):
        return "Heading"
    if "browse-button" in kinds or "input:file" in (f.get("input") or []):
        return "File Upload"
    return None


def annotate_fields(fields):
    """Give every field a stable id: DOM/React field id when captured, else section+type+occurrence."""
    section, seen = 0, {}
    for i, f in enumerate(fields):
        lt = layout_type(f)
        f["layout_type"] = lt
        if lt == "Divider":
            section += 1
        f["section"] = section
        base = lt or "field"
        seen[base] = seen.get(base, 0) + 1
        f["occurrence"] = seen[base]
        f["layout_id"] = f"s{section}:{base.lower().replace(' ', '-')}:{seen[base]}"
        f["uid"] = str(f.get("field_id") or f.get("dom_id") or f"idx-{f.get('index', i)}")
        kinds = " ".join(_kinds(f))
        if "contact" in kinds:
            f["contact"] = {"multi": "multi-contact" in kinds, "column_id": f.get("column_id"),
                            "column_name": f.get("column_name") or f.get("label")}
    return fields


def resolve_columns(fields, columns):
    """Match captured column names (Details panel, else label) to sheet-export columns; id only when unique."""
    by = {}
    for c in columns or []:
        by.setdefault(key(c.get("title") or c.get("name")), []).append(c)
    for f in fields:
        if f.get("layout_type") or f.get("column_id") and f.get("column_name"):
            continue
        name = f.get("column_name") or f.get("column_label") or f.get("label")
        hits = by.get(key(name), [])
        f["column_match"] = "details" if f.get("column_name") else "label"
        if len(hits) == 1:
            f["column_id"] = hits[0]["id"]
            f.setdefault("column_name", hits[0].get("title") or hits[0].get("name"))
        elif hits:
            f["column_match"] = "ambiguous"
        else:
            f["column_match"] = "unmatched"
        if f.get("contact"):
            f["contact"]["column_id"] = f.get("column_id")
            f["contact"]["column_name"] = f.get("column_name")
    return fields


def identity(f):
    return {k: f.get(k) for k in ("index", "uid", "label", "layout_type", "layout_id", "column_id", "column_name")
            if f.get(k) is not None}


def _label_index(fields):
    idx = {}
    for f in fields:
        for lab in {key(x) for x in (f.get("label"), f.get("heading"), f.get("layout_type")) if x}:
            idx.setdefault(lab, []).append(f)
    return idx


def split_targets(text, idx):
    """Split comma-joined target labels (labels may themselves contain commas) into known labels.
    Returns (partition | None, ambiguous)."""
    toks = [t.strip() for t in text.split(",")]
    found = []

    def go(i, acc):
        if len(found) > 20:
            return
        if i == len(toks):
            found.append(list(acc))
            return
        for j in range(len(toks), i, -1):
            cand = ", ".join(toks[i:j])
            if key(cand) in idx:
                go(j, acc + [cand])

    go(0, [])
    if not found:
        return None, False
    found.sort(key=len)
    return found[0], len(found) > 1 and len(found[0]) == len(found[1])


def parse_rules(parts):
    """Mirror of the GridWorks importer's clause parser: When <label> <op> [value] (and|or ...) then show|hide <targets>."""
    ps = [p.strip() for p in parts if p and p.strip()]
    skip = lambda i: next(j for j in range(i, len(ps) + 1) if j >= len(ps) or key(ps[j]) not in CHROME)
    out, i = [], 0
    while i < len(ps):
        if key(ps[i]) != "when":
            i += 1
            continue
        i += 1
        conds, join, err = [], None, None
        while True:
            if i + 1 >= len(ps):
                err = "malformed_clause"
                break
            label = ps[i]
            i = skip(i + 1)
            op = ps[i] if i < len(ps) else ""
            i += 1
            value = None
            if key(op) not in BLANK_OPS:
                value = ps[i] if i < len(ps) else None
                i += 1
                if value is None:
                    err = "malformed_clause"
                    break
            conds.append({"label": label, "operator": op, "operand": value})
            i = skip(i)
            nxt = key(ps[i]) if i < len(ps) else ""
            if nxt == "then":
                i += 1
                break
            if nxt not in ("and", "or") or (join and join != nxt):
                err = "malformed_clause"
                break
            join = nxt
            i += 1
        if err:
            out.append({"error": err})
            continue
        i = skip(i)
        action = key(ps[i]) if i < len(ps) else ""
        i += 1
        if action not in ("show", "hide") or i >= len(ps):
            out.append({"error": "unsupported_action" if action not in ("show", "hide") else "malformed_clause"})
            continue
        out.append({"match": "any" if join == "or" else "all", "conditions": conds, "action": action,
                    "targets_text": ps[i]})
        i += 1
    return out


def _ref(cands):
    if len(cands) == 1:
        return {"identity": identity(cands[0])}
    return {"candidates": [identity(c) for c in cands]}


def annotate_rules(fields):
    """Add rec['structured'] to each logic rule record, with source/target identities."""
    idx = _label_index(fields)
    for owner in fields:
        for rec in owner.get("logic_rules") or []:
            parts = rec.get("parts") if isinstance(rec, dict) else None
            if not parts:
                continue
            res = []
            for clause in parse_rules(parts):
                if "error" in clause:
                    res.append(clause)
                    continue
                for c in clause["conditions"]:
                    cands = idx.get(key(c["label"]), [])
                    own = [f for f in cands if f is owner]
                    # a rule is listed on its source field's Logic tab, which settles duplicate labels
                    src = own or cands
                    c["source"] = _ref(src) if src else {"error": "source_not_captured"}
                    if c["operand"] and EMAIL.search(c["operand"]) and src and src[0].get("contact"):
                        c["operand_contact"] = {"name": EMAIL.sub("", c["operand"]).strip(" <>()") or None,
                                                "email": EMAIL.search(c["operand"]).group(0)}
                names, amb = split_targets(clause.pop("targets_text"), idx)
                if names is None:
                    clause["targets"], clause["target_error"] = [], "target_not_captured"
                else:
                    clause["targets"] = [dict(label=n, **_ref(idx[key(n)])) for n in names]
                    if amb:
                        clause["target_split_ambiguous"] = True
                res.append(clause)
            rec["structured"] = res
    return fields


def enrich_definition(defn, columns=None):
    fields = defn.get("fields") or []
    annotate_fields(fields)
    if columns is not None:
        resolve_columns(fields, columns)
    annotate_rules(fields)
    return defn


def stats(defs):
    """Counts of identity coverage, for reporting."""
    s = dict(fields=0, with_column_id=0, layout_fields=0, rules=0, targets=0, targets_resolved=0, sources=0, sources_resolved=0)
    for d in defs:
        for f in d.get("fields", []):
            s["fields"] += 1
            s["with_column_id"] += bool(f.get("column_id"))
            s["layout_fields"] += bool(f.get("layout_type"))
            for r in f.get("logic_rules") or []:
                for cl in r.get("structured", []) if isinstance(r, dict) else []:
                    s["rules"] += 1
                    for c in cl.get("conditions", []):
                        s["sources"] += 1
                        s["sources_resolved"] += "identity" in c.get("source", {})
                    for t in cl.get("targets", []):
                        s["targets"] += 1
                        s["targets_resolved"] += "identity" in t
    return s
