"""Convert a Smartsheet workspace export into GridWorks SQL (no database or Node needed).

  python scripts/gridworks_import.py --workspace-id 66900043 [--internal-domains hdrinc.com]

Reads  sample_export/<ws>/  (sheets, sharing, summary, discussions, attachments, filters,
       publish, reports, dashboards, ui_capture / auto/ui_capture).
Writes import_out/<ws>/
  001_import.sql        idempotent upserts for GridWorks tables (ids are deterministic uuid5 of the
                        Smartsheet ids, so re-running at cutover updates instead of duplicating)
  002_artifacts.sql     creates import_artifacts and loads everything GridWorks has no table for yet
                        (conditional formatting, workflows, forms, filters, reports, dashboards,
                        publish settings, cell formats) so it is preserved for later features
  storage/<key>         attachment files laid out by storage_key (copy into the storage root/container)
  dry_run_report.json   what was mapped, down-mapped, or could not be mapped
Offline and read-only with respect to Smartsheet.
"""
import argparse
import csv
import datetime
import glob
import json
import os
import re
import shutil
import sys
import uuid
from collections import Counter, defaultdict

NS = uuid.UUID("6f1d2c1e-5b1a-4c55-9a53-0d6a6e0c9a11")
# Identifier-style numeric columns (project numbers, IDs) must not show thousands separators.
ID_LIKE_NAME = re.compile(r"(\bnumber|\bno\.?|\bid|#)\s*$|^\s*id\b", re.IGNORECASE)
SUPPORTED_FUNCS = {
    "IF", "IFERROR", "ISERROR", "CHILDREN", "PARENT", "HASCHILDREN", "TODAY", "SUM", "AVG", "AVERAGE",
    "MIN", "MAX", "COUNT", "CALCPERCENT", "AND", "OR", "NOT", "ISBLANK", "ROUND", "ABS", "INT",
    "NETDAYS", "DATE", "LEN", "UPPER", "LOWER",
    "INDEX", "MATCH", "VLOOKUP", "COLLECT", "COUNTIF", "COUNTIFS", "SUMIF", "SUMIFS", "AVERAGEIF", "AVERAGEIFS",
    "JOIN", "SUBSTITUTE", "ISEVEN", "ISODD", "ISNUMBER", "ISTEXT", "ISDATE", "ISBOOLEAN", "CONTAINS", "HAS",
    "COUNTM", "VALUE", "DAY", "MONTH", "YEAR", "WEEKDAY", "WEEKNUMBER", "YEARDAY", "DATEONLY", "NETWORKDAYS",
    "WORKDAY", "LEFT", "RIGHT", "MID", "FIND", "SEARCH", "PROPER", "TRIM", "CLEAN", "CHAR", "CODE",
    "CONCATENATE", "REPLACE", "EXACT", "ROUNDUP", "ROUNDDOWN", "MOD", "SQRT", "POWER", "LN", "LOG", "EXP",
    "SIGN", "CEILING", "FLOOR", "MEDIAN", "STDEV", "STDEVP", "PRODUCT", "LARGE", "SMALL", "COUNTA",
    "ANCESTORS", "SIBLINGS", "DESCENDANTS",
}
ROLE_MAP = {"VIEWER": "viewer", "COMMENTER": "commenter", "EDITOR": "editor", "EDITOR_SHARE": "editor",
            "ADMIN": "admin", "OWNER": "owner"}
ROLE_RANK = {"viewer": 0, "commenter": 1, "editor": 2, "admin": 3, "owner": 4}
TYPE_MAP = {"PICKLIST": "dropdown", "MULTI_PICKLIST": "dropdown", "DATE": "date", "DATETIME": "date",
            "ABSTRACT_DATETIME": "date", "CHECKBOX": "checkbox", "CONTACT_LIST": "contact",
            "MULTI_CONTACT_LIST": "contact", "TEXT_NUMBER": "text", "DURATION": "text", "PREDECESSOR": "text"}


def uid(kind, src):
    return str(uuid.uuid5(NS, f"{kind}:{src}"))


def q(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("\x00", "").replace("'", "''") + "'"


def qj(v):
    return q(json.dumps(v, ensure_ascii=False, separators=(",", ":"))) + "::jsonb"


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def bracket_bare_columns(s, titles):
    """Smartsheet allows bare single-word column names (e.g. Phase); GridWorks requires [Phase]."""
    by_lower = {t.lower(): t for t in titles}
    out = []
    for m in re.finditer(r'"(?:[^"]|"")*"|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_.]*|[^"\[A-Za-z_]+|.', s):
        tok = m.group(0)
        if re.match(r"[A-Za-z_]", tok) and tok.upper() not in ("TRUE", "FALSE") and tok.lower() in by_lower \
                and not re.match(r"\s*\(", s[m.end():]):
            tok = f"[{by_lower[tok.lower()]}]"
        out.append(tok)
    return "".join(out)


def translate_formula(f, titles=(), xrefs=()):
    """Smartsheet formula -> GridWorks formula, or (None, reason) when GridWorks cannot run it."""
    if not f:
        return None, "empty"
    s = re.sub(r"\]@(row|cell)\b", "]", f.lstrip("="))
    s = re.sub(r"@(row|cell)\b", "", s)
    names = []
    if "{" in s:
        # Mask {Sheet - Column} references so column bracketing and the function scan ignore their text.
        def mask(m):
            names.append(m.group(1))
            return "{#%d}" % (len(names) - 1)
        s = re.sub(r"\{([^{}]*)\}", mask, s)
        missing = [n for n in names if n.lower() not in {x.lower() for x in xrefs}]
        if missing or "{" in re.sub(r"\{#\d+\}", "", s):
            return None, "cross-sheet reference to a sheet outside this import: " + ", ".join(missing or ["?"])
    if titles:
        s = bracket_bare_columns(s, titles)
    if "@" in s:
        return None, "unsupported @ reference"
    bad = sorted({fn for fn in re.findall(r"\b([A-Z][A-Z0-9_.]*)\s*\(", re.sub(r'"[^"]*"|\[[^\]]*\]|\{[^}]*\}', "", s))} - SUPPORTED_FUNCS)
    if bad:
        return None, "unsupported function(s): " + ", ".join(bad)
    s = re.sub(r"\{#(\d+)\}", lambda m: "{" + names[int(m.group(1))] + "}", s)
    return s, None


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def cell_value(c, gw_type):
    v = c.get("value")
    ov = c.get("objectValue")
    if v is None:
        return None
    if gw_type == "contact":
        if isinstance(ov, dict) and ov.get("email"):
            return ov["email"].lower()
        if isinstance(ov, dict) and ov.get("values"):
            return ", ".join(x.get("email", x.get("name", "")) for x in ov["values"]).lower()
        return str(v).lower()
    if gw_type == "date":
        return str(v)[:10]
    if gw_type == "checkbox":
        return bool(v)
    if gw_type == "number":
        return v if is_num(v) else None
    if isinstance(ov, dict) and ov.get("objectType") == "MULTI_PICKLIST":
        return ", ".join(ov.get("values", []))
    return v if not isinstance(v, float) or v != int(v) else int(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace-id", required=True)
    ap.add_argument("--src", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--internal-domains", default="hdrinc.com")
    ap.add_argument("--no-files", action="store_true", help="do not copy attachment files")
    ap.add_argument("--workspace-admin", action="append", default=[], metavar="EMAIL",
                    help="grant this user workspace-level owner (repeatable); Smartsheet workspace shares are not "
                         "always readable, and without one nobody can add sheets to the imported workspace")
    a = ap.parse_args()
    src = a.src or os.path.join("sample_export", a.workspace_id)
    out = a.out or os.path.join("import_out", a.workspace_id)
    internal = {d.strip().lower() for d in a.internal_domains.split(",")}
    os.makedirs(out, exist_ok=True)
    sql, art = [], []
    rep = defaultdict(list)
    stats = Counter()
    users = {}

    def user(email, name=None):
        if not email:
            return None
        email = email.lower()
        typ = "internal" if email.rsplit("@", 1)[-1] in internal else "external"
        users.setdefault(email, (name or email, typ))
        return email

    sheet_files = sorted(glob.glob(os.path.join(src, "sheets", "*.json")))
    if not sheet_files:
        sys.exit(f"no sheets under {src}")
    first = load(sheet_files[0])
    ws_src = (first.get("workspace") or {}).get("id") or a.workspace_id
    ws_name = (first.get("workspace") or {}).get("name") or f"Workspace {ws_src}"
    ws_id = uid("workspace", ws_src)
    owner0 = user(first.get("owner")) or "import@local"
    sql.append(f"INSERT INTO workspaces (id, name, created_by) VALUES ({q(ws_id)}, {q(ws_name)}, {q(owner0)}) "
               "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;")
    ws_shares = {}
    for em in a.workspace_admin:
        em = user(em)
        if em:
            ws_shares[em] = ("owner", users[em][1], datetime.datetime.now(datetime.timezone.utc).isoformat())

    def art_row(kind, source_id, name, payload, sheet_uuid=None):
        art.append(f"({q(uid('artifact', f'{kind}:{source_id}:{name}'))}, {q(kind)}, {q(str(source_id))}, "
                   f"{q(ws_id)}, {q(sheet_uuid)}, {q(name)}, {qj(payload)})")
        stats["artifact_" + kind] += 1

    imported_cols = {}
    for sf in sheet_files:
        dd = load(sf)
        imported_cols[str(dd["id"])] = [c["id"] for c in dd["columns"]]

    for sf in sheet_files:
        d = load(sf)
        sid = str(d["id"])
        sheet_id = uid("sheet", sid)
        owner = user(d.get("owner")) or owner0
        cols_src = d["columns"]
        # Smartsheet cross-sheet references become named xrefs, but only when the source sheet and columns are imported too.
        xref_rows = {}
        for xr in d.get("crossSheetReferences") or []:
            src_cols = imported_cols.get(str(xr.get("sourceSheetId")))
            if not src_cols or xr.get("startColumnId") not in src_cols or xr.get("endColumnId") not in src_cols:
                continue
            a_i, b_i = sorted((src_cols.index(xr["startColumnId"]), src_cols.index(xr["endColumnId"])))
            xref_rows[xr["name"]] = (uid("xref", f"{sid}:{xr['id']}"), uid("sheet", xr["sourceSheetId"]),
                                     [uid("column", f"{xr['sourceSheetId']}:{c}") for c in src_cols[a_i:b_i + 1]])
        rows_src = sorted(d["rows"], key=lambda r: r.get("rowNumber", 0))
        # ---- columns
        vals_by_col = defaultdict(list)
        for r in rows_src:
            for c in r["cells"]:
                if c.get("value") is not None and not str(c.get("formula", "")).startswith("="):
                    vals_by_col[c["columnId"]].append(c["value"])
        colmap, used = {}, set()
        titles = [c["title"] for c in cols_src if c.get("title")]
        sql_cols = []
        for i, c in enumerate(cols_src):
            cid = uid("column", f"{sid}:{c['id']}")
            gw = TYPE_MAP.get(c["type"], "text")
            if c["type"] == "TEXT_NUMBER" and vals_by_col[c["id"]] and all(is_num(v) for v in vals_by_col[c["id"]]):
                gw = "number"
            if c["type"] not in TYPE_MAP:
                rep["unmapped_column_types"].append({"sheet": d["name"], "column": c["title"], "type": c["type"]})
            options, formula = {}, None
            if gw == "dropdown":
                options["choices"] = list(c.get("options") or sorted({str(v) for v in vals_by_col[c["id"]]}))
            ssmeta = {"id": c["id"], "type": c["type"]}
            for k in ("symbol", "format", "hidden", "locked", "validation", "systemColumnType", "autoNumberFormat"):
                if c.get(k) not in (None, False):
                    ssmeta[k] = c[k]
            if c.get("formula"):
                ssmeta["formula"] = c["formula"]
                tf, why = translate_formula(c["formula"], titles, xref_rows)
                if tf:
                    gw, formula = "formula", tf
                    options["format"] = "number" if c["type"] == "TEXT_NUMBER" else "date" if c["type"] in ("DATE", "DATETIME") else "text"
                    stats["column_formulas_translated"] += 1
                    rep["translated_formulas"].append({"sheet": d["name"], "columns": titles, "xrefs": list(xref_rows), "formula": tf})
                else:
                    rep["column_formulas_not_translated"].append(
                        {"sheet": d["name"], "column": c["title"], "formula": c["formula"], "reason": why})
            if (gw == "number" or options.get("format") == "number") and ID_LIKE_NAME.search(c.get("title") or ""):
                options["noSeparators"] = True
            options["smartsheet"] = ssmeta
            name = (c["title"] or f"Column {i + 1}").strip() or f"Column {i + 1}"
            base, n = name, 2
            while name.lower() in used:
                name = f"{base} ({n})"
                n += 1
            if name != c["title"]:
                rep["renamed_columns"].append({"sheet": d["name"], "from": c["title"], "to": name})
            used.add(name.lower())
            colmap[c["id"]] = (cid, gw, formula)
            sql_cols.append(
                f"({q(cid)}, {q(sheet_id)}, {q(name)}, {q(gw)}, {qj(options)}, {q(formula)}, {float(i + 1)}, "
                f"{int(c.get('width') or 150)}, {q(bool(c.get('primary')))})")
            stats["columns"] += 1
        # ---- settings
        filters = (load(os.path.join(src, "filters", f"{sid}.json"), {}) or {}).get("data", [])
        publish = load(os.path.join(src, "publish", f"{sid}.json"))
        cap = load(os.path.join(src, "auto", f"ui_capture_{sid}.json")) or load(os.path.join(src, f"ui_capture_{sid}.json")) or {}
        cap_cf = cap.get("conditional_formatting_rules") or (load(os.path.join(src, f"ui_capture_{sid}.json"), {}) or {}).get("conditional_formatting_rules") or []
        settings = {"smartsheet": {"id": d["id"], "permalink": d.get("permalink"), "ganttConfig": d.get("ganttConfig"),
                                   "ganttEnabled": d.get("ganttEnabled"), "dependenciesEnabled": d.get("dependenciesEnabled"),
                                   "importedFrom": "smartsheet", "version": d.get("version")}}
        created, modified = d.get("createdAt"), d.get("modifiedAt")
        sql.append(
            "INSERT INTO sheets (id, workspace_id, name, settings, created_by, created_at, updated_at) VALUES "
            f"({q(sheet_id)}, {q(ws_id)}, {q(d['name'])}, {qj(settings)}, {q(owner)}, {q(created)}, {q(modified)}) "
            "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, settings = EXCLUDED.settings, updated_at = EXCLUDED.updated_at;")
        sql.append("INSERT INTO sheet_columns (id, sheet_id, name, type, options, formula, position, width, is_primary) VALUES\n  "
                   + ",\n  ".join(sql_cols)
                   + "\nON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, type = EXCLUDED.type, options = EXCLUDED.options, "
                     "formula = EXCLUDED.formula, position = EXCLUDED.position, width = EXCLUDED.width, is_primary = EXCLUDED.is_primary;")
        if xref_rows:
            sql.append("INSERT INTO sheet_xrefs (id, sheet_id, name, source_sheet_id, source_column_ids, created_by) VALUES\n  "
                       + ",\n  ".join(f"({q(i)}, {q(sheet_id)}, {q(n)}, {q(s)}, {qj(cs)}, {q(owner)})"
                                      for n, (i, s, cs) in xref_rows.items())
                       + "\nON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, source_sheet_id = EXCLUDED.source_sheet_id, "
                         "source_column_ids = EXCLUDED.source_column_ids;")
            stats["xrefs"] += len(xref_rows)
        # ---- rows
        row_uuid = {r["id"]: uid("row", f"{sid}:{r['id']}") for r in rows_src}
        row_sql, cell_formats, fmt_palette = [], {}, {}
        for r in rows_src:
            cells = {}
            for c in r["cells"]:
                cid, gw, colf = colmap.get(c["columnId"], (None, None, None))
                if cid is None or colf:
                    continue
                fm = c.get("formula")
                if fm and str(fm).startswith("="):
                    tf, why = translate_formula(fm, titles, xref_rows)
                    if tf:
                        cells[cid] = "=" + tf
                        stats["cell_formulas_translated"] += 1
                        continue
                    if fm == next((x.get("formula") for x in cols_src if x["id"] == c["columnId"]), None):
                        stats["cells_inheriting_untranslated_column_formula"] += 1
                    else:
                        rep["cell_formulas_replaced_by_value"].append(
                            {"sheet": d["name"], "row": r.get("rowNumber"), "formula": fm, "reason": why})
                v = cell_value(c, gw)
                if gw == "text" and isinstance(v, str) and v.startswith("="):
                    v = "'" + v
                if v is not None and v != "":
                    cells[cid] = v
                # conditionalFormat is derived from the CF rules (stored separately), so only the static format is kept,
                # as an index into a palette of distinct format strings.
                if c.get("format"):
                    idx = fmt_palette.setdefault(c["format"], len(fmt_palette))
                    cell_formats.setdefault(str(r["id"]), {})[str(c["columnId"])] = idx
                if c.get("hyperlink") or c.get("linkInFromCell"):
                    rep["cell_links_dropped"].append({"sheet": d["name"], "row": r.get("rowNumber")})
            parent = row_uuid.get(r.get("parentId")) if r.get("parentId") else None
            row_sql.append(
                f"({q(row_uuid[r['id']])}, {q(sheet_id)}, {q(parent)}, {float(r.get('rowNumber', 0))}, {qj(cells)}, "
                f"{q(owner)}, {q(r.get('createdAt'))}, {q(owner)}, {q(r.get('modifiedAt'))})")
            stats["rows"] += 1
        for i in range(0, len(row_sql), 200):
            sql.append("INSERT INTO sheet_rows (id, sheet_id, parent_id, sort_order, cells, created_by, created_at, updated_by, updated_at) VALUES\n  "
                       + ",\n  ".join(row_sql[i:i + 200])
                       + "\nON CONFLICT (id) DO UPDATE SET parent_id = EXCLUDED.parent_id, sort_order = EXCLUDED.sort_order, "
                         "cells = EXCLUDED.cells, updated_at = EXCLUDED.updated_at;")
        # ---- summary fields
        sm = load(os.path.join(src, "summary", f"{sid}.json"), {}) or {}
        for i, f in enumerate(sm.get("fields", [])):
            t = TYPE_MAP.get(f.get("type"), "text")
            ov = f.get("objectValue")
            val = ov if isinstance(ov, (str, int, float, bool)) else f.get("displayValue")
            opts = {"smartsheet": {"id": f["id"], "formula": f.get("formula")}}
            if f.get("formula"):
                rep["summary_formulas_stored_as_values"].append({"sheet": d["name"], "field": f.get("title"), "formula": f["formula"]})
            sum_id = uid("summary", f"{sid}:{f['id']}")
            sql.append("INSERT INTO summary_fields (id, sheet_id, name, type, options, value, position) VALUES "
                       f"({q(sum_id)}, {q(sheet_id)}, {q(f.get('title', ''))}, {q('number' if is_num(val) else t)}, "
                       f"{qj(opts)}, {qj(val)}, {float(i + 1)}) ON CONFLICT (id) DO UPDATE SET value = EXCLUDED.value, options = EXCLUDED.options;")
            stats["summary_fields"] += 1
        # ---- comments
        for th in (load(os.path.join(src, "discussions", f"{sid}.json"), {}) or {}).get("data", []):
            rid = row_uuid.get(th.get("parentId")) if th.get("parentType") == "ROW" else None
            if not rid:
                rep["discussions_not_on_a_row"].append({"sheet": d["name"], "title": th.get("title")})
                continue
            for cm in th.get("comments", []):
                em = user((cm.get("createdBy") or {}).get("email"), (cm.get("createdBy") or {}).get("name")) or owner
                cm_id = uid("comment", f"{sid}:{cm['id']}")
                sql.append("INSERT INTO comments (id, sheet_id, row_id, author_email, body, created_at) VALUES "
                           f"({q(cm_id)}, {q(sheet_id)}, {q(rid)}, {q(em)}, {q(cm.get('text', ''))}, {q(cm.get('createdAt'))}) "
                           "ON CONFLICT (id) DO NOTHING;")
                stats["comments"] += 1
        # ---- attachments
        for at in (load(os.path.join(src, "attachments", f"{sid}.json"), {}) or {}).get("data", []):
            rid = row_uuid.get(at.get("parentId")) if at.get("parentType") == "ROW" else None
            if not rid or not at.get("downloaded"):
                rep["attachments_not_imported"].append({"sheet": d["name"], "name": at.get("name"),
                                                        "parentType": at.get("parentType"), "type": at.get("attachmentType"),
                                                        "downloaded": bool(at.get("downloaded"))})
                continue
            aid = uid("attachment", f"{sid}:{at['id']}")
            fname = re.sub(r'[\\/:*?"<>|]', "_", at.get("name", "file"))
            stem, ext = os.path.splitext(fname)
            key = f"{sheet_id}/{rid}/{aid}/{stem[:40].rstrip()}{ext[:12]}"
            srcf = os.path.join(src, at["downloaded"])
            if not a.no_files and os.path.exists(srcf):
                dst = os.path.join(out, "storage", *key.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(srcf, dst)
            em = user((at.get("createdBy") or {}).get("email")) or owner
            sql.append("INSERT INTO attachments (id, sheet_id, row_id, file_name, content_type, size_bytes, storage_key, uploaded_by, created_at) VALUES "
                       f"({q(aid)}, {q(sheet_id)}, {q(rid)}, {q(fname)}, {q(at.get('mimeType') or 'application/octet-stream')}, "
                       f"{int(os.path.getsize(srcf)) if os.path.exists(srcf) else int((at.get('sizeInKb') or 0) * 1024)}, {q(key)}, {q(em)}, {q(at.get('createdAt'))}) "
                       "ON CONFLICT (id) DO NOTHING;")
            stats["attachments"] += 1
        # ---- shares
        seen = {}
        for sh in (load(os.path.join(src, "sharing", f"{sid}.json"), {}) or {}).get("data", []):
            em = (sh.get("email") or "").lower()
            if sh.get("type") == "GROUP" or not em:
                rep["shares_not_imported"].append({"sheet": d["name"], "type": sh.get("type"), "name": sh.get("name")})
                continue
            role = ROLE_MAP.get(sh.get("accessLevel"), "viewer")
            typ = user(em, sh.get("name")) and users[em][1]
            if typ == "external" and ROLE_RANK[role] > ROLE_RANK["editor"]:
                rep["external_shares_downmapped"].append({"sheet": d["name"], "email": em, "from": sh.get("accessLevel"), "to": "editor"})
                role = "editor"
            elif sh.get("accessLevel") == "EDITOR_SHARE":
                rep["editor_share_downmapped"].append({"sheet": d["name"], "email": em})
            if role == "owner" and em != owner:
                role = "admin"
            if sh.get("scope") == "WORKSPACE":
                prev = ws_shares.get(em)
                if not prev or ROLE_RANK[role] > ROLE_RANK[prev[0]]:
                    ws_shares[em] = (role, typ, sh.get("createdAt"))
            elif em not in seen or ROLE_RANK[role] > ROLE_RANK[seen[em][0]]:
                seen[em] = (role, typ, sh.get("createdAt"))
        for em, (role, typ, ts) in seen.items():
            sql.append("INSERT INTO shares (id, sheet_id, email, role, user_type, invited_by, created_at) VALUES "
                       f"({q(uid('share', f'{sid}:{em}'))}, {q(sheet_id)}, {q(em)}, {q(role)}, {q(typ)}, {q(owner)}, {q(ts)}) "
                       "ON CONFLICT (id) DO UPDATE SET role = EXCLUDED.role;")
            stats["shares_" + typ] += 1
        # ---- artifacts GridWorks cannot model yet
        if filters:
            art_row("filters", sid, d["name"], filters, sheet_id)
        if publish and any(v for k, v in publish.items() if "Enabled" in k and v):
            art_row("publish", sid, d["name"], publish, sheet_id)
            rep["published_sheets"].append({"sheet": d["name"], "settings": {k: v for k, v in publish.items() if v}})
        if cap_cf:
            art_row("conditional_formatting", sid, d["name"],
                    {"rules": cap_cf, "styles": cap.get("conditional_formatting_styles") or []}, sheet_id)
        if cap.get("workflows"):
            art_row("workflows", sid, d["name"], cap["workflows"], sheet_id)
        if cap.get("forms"):
            art_row("forms", sid, d["name"],
                    {"forms": cap["forms"], "definitions": cap.get("form_definitions") or []}, sheet_id)
            if not cap.get("form_definitions"):
                rep["forms_without_field_definitions"].append(d["name"])
        if cell_formats:
            art_row("cell_formats", sid, d["name"],
                    {"palette": list(fmt_palette), "cells": cell_formats}, sheet_id)
        for kind in ("updaterequests", "sentupdaterequests"):
            data = (load(os.path.join(src, kind, f"{sid}.json"), {}) or {}).get("data", [])
            if data:
                art_row(kind, sid, d["name"], data, sheet_id)
        if not cap:
            rep["sheets_without_ui_capture"].append(d["name"])
        stats["sheets"] += 1

    for em, (role, typ, ts) in ws_shares.items():
        sql.append("INSERT INTO shares (id, workspace_id, email, role, user_type, invited_by, created_at) VALUES "
                   f"({q(uid('wsshare', f'{ws_src}:{em}'))}, {q(ws_id)}, {q(em)}, {q(role)}, {q(typ)}, {q(owner0)}, {q(ts)}) "
                   "ON CONFLICT (id) DO UPDATE SET role = EXCLUDED.role;")
        stats["workspace_shares"] += 1
    for kind, folder in (("report", "reports"), ("dashboard", "dashboards")):
        for f in glob.glob(os.path.join(src, folder, "*.json")):
            j = load(f)
            if j:
                art_row(kind, j.get("id"), j.get("name", ""), j)
    for em in list(users):
        pass
    user_sql = [
        f"INSERT INTO users (id, email, display_name, user_type, issuer) VALUES ({q(uid('user', em))}, {q(em)}, {q(nm)}, {q(t)}, 'smartsheet-import') ON CONFLICT (email) DO NOTHING;"
        for em, (nm, t) in sorted(users.items())]

    header = "-- Generated by scripts/gridworks_import.py. Idempotent; safe to re-run.\nBEGIN;\n"
    with open(os.path.join(out, "001_import.sql"), "w", encoding="utf-8") as fh:
        fh.write(header + "\n".join(user_sql + sql) + "\nCOMMIT;\n")
    with open(os.path.join(out, "002_artifacts.sql"), "w", encoding="utf-8") as fh:
        fh.write(header + """CREATE TABLE IF NOT EXISTS import_artifacts (
  id           TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,
  source_id    TEXT NOT NULL,
  workspace_id TEXT REFERENCES workspaces(id) ON DELETE CASCADE,
  sheet_id     TEXT REFERENCES sheets(id) ON DELETE CASCADE,
  name         TEXT NOT NULL,
  payload      JSONB NOT NULL,
  imported_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_import_artifacts_sheet ON import_artifacts (sheet_id, kind);
""")
        for i in range(0, len(art), 25):
            fh.write("INSERT INTO import_artifacts (id, kind, source_id, workspace_id, sheet_id, name, payload) VALUES\n  "
                     + ",\n  ".join(art[i:i + 25])
                     + "\nON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, imported_at = CURRENT_TIMESTAMP;\n")
        fh.write("COMMIT;\n")
    with open(os.path.join(out, "formula_check.json"), "w", encoding="utf-8") as fh:
        json.dump({"translated": rep.pop("translated_formulas", []), "untranslated": rep["column_formulas_not_translated"]},
                  fh, ensure_ascii=False)
    report = {"counts": dict(stats), "issues": {k: {"count": len(v), "sample": v[:15]} for k, v in rep.items()}}
    with open(os.path.join(out, "dry_run_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
    print(json.dumps(report["counts"], indent=1))
    for k, v in rep.items():
        print(f"  {k}: {len(v)}")
    print("Output:", out)


if __name__ == "__main__":
    main()
