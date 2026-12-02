"""Unattended, resumable, headless capture of the Smartsheet items the API cannot export:
automation workflows (full list), conditional-formatting rules (with complete target columns)
and forms. Needs no VS Code tools and no clicks; reuses the session saved by ui_login.py.

Usage (project root):
  python scripts\\ui_extract.py targets --workspace-id 66900043        # build targets CSV from the API export
  python scripts\\ui_extract.py run --targets sample_export\\66900043\\ui_targets.csv [--force] [--limit N]

targets CSV columns: id,name,permalink   (any sheet the logged-in user can open)
Output: <out>\\ui_capture_<sheet_id>.json per sheet (same schema as the earlier manual captures);
progress is checkpointed per sheet, so a restart resumes. Failures go to <out>\\ui_errors.log.
Exit codes: 0 done, 2 some sheets failed, 3 session expired (run ui_login.py).
"""
import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ui_form_identity import enrich_definition, stats as identity_stats  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "auth" / "smartsheet_state.json"
VIEWPORT = {"width": 1824, "height": 1068}
# Headless Edge advertises "HeadlessChrome"; the forms micro-frontend refuses to load for that UA.
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0")


SHEETS_DIR = ROOT / "sample_export" / "66900043" / "sheets"  # overridden by run()/enrich from --targets dir


class SessionExpired(Exception):
    pass


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def real_click(page, loc):
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(250)
    b = loc.bounding_box()
    page.mouse.click(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)


def last_rect_click(page, loc):
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(250)
    p = loc.evaluate("e=>{const r=e.getClientRects();const l=r[r.length-1];"
                     "return {x:l.x+Math.min(l.width/2,40),y:l.y+l.height/2}}")
    page.mouse.click(p["x"], p["y"])


def open_sheet(page, permalink):
    url = permalink.split("?")[0] + "?view=grid"
    page.goto(url, wait_until="domcontentloaded", timeout=90000)
    try:
        page.wait_for_selector('button.toolbarButton:has-text("Automation")', timeout=90000)
    except PWTimeout:
        if any(s in page.url for s in ("/login", "/sso", "/auth")):
            raise SessionExpired(page.url)
        raise
    page.wait_for_timeout(5000)
    if any(s in page.url for s in ("/login", "/sso", "/auth")):
        raise SessionExpired(page.url)


# ---------------------------------------------------------------- workflows
def parse_workflows(text):
    lines = [ln.strip() for ln in text.split("\n")]
    out, cur, i = [], None, 0

    def nxt(i):
        i += 1
        while i < len(lines) and not lines[i]:
            i += 1
        return i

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
            out.append(cur)
            i = nxt(i)
            cur["trigger"] = lines[i] if i < len(lines) else ""
        elif cur and ln in ("Actions:", "Recipients:"):
            i = nxt(i)
            cur["actions" if ln == "Actions:" else "recipients"] = lines[i] if i < len(lines) else ""
        elif cur and ln.startswith("Last ran on"):
            cur["last_ran"] = ln[len("Last ran on "):]
        elif cur and ln.startswith("Last modified by"):
            cur["last_modified"] = ln[len("Last modified by "):]
        i += 1
    return out


def capture_workflows(page):
    page.locator('button.toolbarButton:has-text("Automation")').first.dispatch_event("click")
    page.wait_for_timeout(1500)
    item = page.locator("li.menuItem", has_text="Manage automation workflows").first
    if item.count() == 0:
        return {"count": None, "workflows": [], "note": "no manage item"}
    m = re.search(r"(\d+)\s*$", item.inner_text().strip())
    count = int(m.group(1)) if m else 0
    if count == 0:
        page.keyboard.press("Escape")
        return {"count": 0, "workflows": []}
    item.dispatch_event("click")
    text = ""
    for _ in range(20):
        page.wait_for_timeout(1000)
        d = page.locator("[role=dialog]")
        if d.count():
            text = d.last.inner_text()
            if text.count("Trigger:") >= count or (_ > 12 and "Trigger:" in text):
                break
    wfs = parse_workflows(text)
    close_workflow_dialog(page)
    return {"count": count, "workflows": wfs, "parsed_ok": len(wfs) == count}


def close_workflow_dialog(page):
    for _ in range(8):
        btn = page.locator(".lodestar-portal-container header button, .lodestar-portal-container header a").first
        if btn.count() == 0:
            return
        try:
            real_click(page, btn)
        except Exception:
            pass
        page.wait_for_timeout(1000)


# ----------------------------------------------------- conditional formatting
CF_BTN_JS = """()=>{const t=[...document.querySelectorAll('title')].find(x=>x.textContent.includes('conditional formatting'));
if(!t)return null;const b=t.closest('button');if(!b)return null;const r=b.getBoundingClientRect();
if(!r.width)return null;return {x:r.x+r.width/2,y:r.y+r.height/2}}"""

SCAN_JS = """async()=>{const d=[...document.querySelectorAll('[role=dialog]')].find(x=>x.innerText.includes('Select what to format'));
const box=d.querySelector('[data-client-type=lbx]');const seen=new Map();
for(let y=0;y<=box.scrollHeight;y+=150){box.scrollTop=y;await new Promise(r=>setTimeout(r,80));
for(const it of box.querySelectorAll('[data-client-type=lbi].clsStandardListText')){const bg=it.firstElementChild.style.backgroundImage;seen.set(it.textContent.trim(),!!bg&&bg!=='none');}}
return [...seen].filter(x=>x[1]).map(x=>x[0]);}"""


def open_cf(page):
    for _ in range(3):
        p = page.evaluate(CF_BTN_JS)
        if not p:
            more = page.locator('[data-client-id="tlb-170"]')
            if more.count():
                real_click(page, more.first)
                page.wait_for_timeout(1500)
                p = page.evaluate(CF_BTN_JS)
        if p:
            page.mouse.click(p["x"], p["y"])
            try:
                page.wait_for_function(
                    "()=>document.querySelectorAll('td.clsFormatRule').length>0||"
                    "[...document.querySelectorAll('[role=dialog]')].some(d=>d.innerText.includes('Add New Rule'))",
                    timeout=20000)
                page.wait_for_timeout(2000)
                return True
            except PWTimeout:
                pass
        page.keyboard.press("Escape")
        page.wait_for_timeout(1000)
    return False


STYLE_JS = """()=>[...document.querySelectorAll('td.clsFormatRule')].map(td=>{
const el=td.closest('tr').querySelector('div[data-client-id^="120:"]');
if(!el)return null;const s=getComputedStyle(el);
const rgb=c=>{const m=c.match(/\\d+/g);return m?'#'+m.slice(0,3).map(x=>(+x).toString(16).padStart(2,'0')).join('').toUpperCase():null};
return {background:rgb(s.backgroundColor),color:rgb(s.color),bold:+s.fontWeight>=600,italic:s.fontStyle==='italic',
underline:s.textDecorationLine.includes('underline'),strikethrough:s.textDecorationLine.includes('line-through'),
font_size:s.fontSize,font_family:s.fontFamily,text_align:s.textAlign}})"""


def capture_cf(page):
    if not open_cf(page):
        return {"rules": [], "error": "cf dialog did not open"}
    rows = page.locator("td.clsFormatRule")
    n = rows.count()
    rules = []
    for i in range(n):
        txt = " ".join(rows.nth(i).inner_text().split())
        if txt.startswith("Example Rule") and n == 1:
            n = 0
            break
        rules.append(txt)
    styles = page.evaluate(STYLE_JS)[:len(rules)] if rules else []
    for i, txt in enumerate(rules):
        if not re.search(r"\.\.\.\s*$", txt):
            continue
        for attempt in range(2):
            try:
                last_rect_click(page, rows.nth(i).locator('a[data-client-id="172"]'))
                page.wait_for_selector('[role=dialog]:has-text("Select what to format")', timeout=8000)
                page.wait_for_timeout(700)
                cols = page.evaluate(SCAN_JS)
                cancel = page.locator('[role=dialog]', has_text="Select what to format") \
                    .locator('[data-client-id="102"]')
                real_click(page, cancel)
                page.wait_for_timeout(700)
                head = re.sub(r"\s*to the .*$", "", txt)
                rules[i] = {"rule": f"{head} to the columns: {', '.join(cols)}",
                            "format_columns": cols, "was_truncated": True}
                break
            except Exception:
                if page.locator('[role=dialog]:has-text("Select what to format")').count():
                    try:
                        real_click(page, page.locator('[role=dialog]', has_text="Select what to format")
                                   .locator('[data-client-id="102"]'))
                    except Exception:
                        pass
                page.wait_for_timeout(800)
                if page.locator("td.clsFormatRule").count() == 0:
                    return {"rules": rules, "error": f"dialog lost at rule {i}"}
    # close main dialog
    try:
        real_click(page, page.locator('[role=dialog]:has-text("Add New Rule")').get_by_text("Cancel", exact=True).last)
        page.wait_for_timeout(1000)
    except Exception:
        pass
    return {"rules": rules, "styles": styles}


# --------------------------------------------------------------------- forms
FORM_JS = """()=>{
const clean=t=>(t||'').replace(/\\s+/g,' ').trim();
const root=document.querySelector('[data-client-id=forms-ui-builder-wrapper]');
const title=root.querySelector('[data-client-id=toggle_formStatus]');
const fields=[...root.querySelectorAll('[data-client-id=field-wrapper-component]')].map((w,i)=>{
 const lab=w.querySelector('label');let label=lab?clean([...lab.querySelectorAll('span')].filter(s=>!s.closest('[data-client-id=component_logic_source_tag]')).map(s=>s.textContent).join(' ')):'';
 const required=!!lab&&/\\*\\s*$/.test(clean(lab.innerText));label=label.replace(/\\s*\\*\\s*$/,'').trim();
 const ids=[...w.querySelectorAll('[data-client-id]')].map(e=>e.getAttribute('data-client-id'));
 const kind=ids.map(x=>x.replace(/-[0-9a-f]{8}-[0-9a-f-]{27,}.*$/,'')).filter(x=>!/^(field-wrapper-component|component_logic|divider_line)/.test(x));
 const radios=[...w.querySelectorAll('input[type=radio]')].map(r=>clean(r.closest('label')?.innerText||r.getAttribute('aria-label')||r.value));
 const checks=[...w.querySelectorAll('input[type=checkbox]')].map(r=>clean(r.closest('label')?.innerText||r.getAttribute('aria-label')||r.value));
 const heading=w.querySelector('[data-client-id=heading_title]');
 const text=clean(w.innerText);
 // Identity hints: stable id-like DOM attributes and React props (column/field ids). Best effort, never throws.
 const idAttr=/^(data-(?!client-id)[\\w-]*(id|key|uid)|id|name)$/i;
 const dom_attrs={};
 for(const e of [w,...w.querySelectorAll('*')].slice(0,60)){for(const a of e.attributes){
  if(idAttr.test(a.name)&&a.value&&a.value.length<80&&!/^\\d+$/.test(a.name))dom_attrs[a.name]=a.value}}
 const react={};
 try{const kf=Object.keys(w).find(k=>k.startsWith('__reactFiber'));let f=kf?w[kf]:null;
  for(let n=0;f&&n<20;n++,f=f.return){const p=f.memoizedProps;if(p&&typeof p==='object'){
   for(const k of Object.keys(p)){if(/^(column|field|element|item|source)?_?(id|name|title)$/i.test(k)||/columnid|fieldid|columnname/i.test(k)){
    const v=p[k];if((typeof v==='string'||typeof v==='number')&&!(k in react))react[k]=v}}}}}catch(e){}
 const pick=(o,re)=>{const k=Object.keys(o).find(k=>re.test(k));return k?String(o[k]):null};
 return {index:i,dom_attrs,react_props:react,
  column_id:pick(react,/column_?id/i),column_name:pick(react,/column_?(name|title)/i),
  field_id:pick(react,/^(field|element)_?id$/i),dom_id:pick(dom_attrs,/^data-.*(field|element|id)/i),label,required,kind:[...new Set(kind)],
  input:[...new Set([...w.querySelectorAll('input,textarea,select,[role=combobox]')].map(e=>(e.tagName+':'+(e.getAttribute('type')||e.getAttribute('role')||'')).toLowerCase()))],
  options:radios.length?radios:checks,has_logic:!!w.querySelector('[data-client-id=component_logic_source_tag],[data-client-id=component_logic_tag]'),
  is_divider:!!w.querySelector('[data-client-id=divider_line]'),heading:heading?clean(heading.innerText):null,
  description:clean(text.replace(label,'').replace(/^Logic\\s*/,'').replace(/^\\*\\s*/,'')).slice(0,500),text:text.slice(0,600)};});
const details=[...root.querySelectorAll('input,textarea')].map(e=>({type:e.type,value:e.value,label:e.getAttribute('aria-label')}));
return {fields,details,active:title?title.getAttribute('aria-checked')??title.querySelector('input')?.checked:null,
 raw_text:clean(root.innerText).slice(0,6000)}}"""

SETTINGS_JS = """()=>{const root=document.querySelector('[data-client-id=forms-ui-builder-wrapper]');
const clean=t=>(t||'').replace(/\\s+/g,' ').trim();
return {text:clean(root.innerText).slice(0,5000),
 inputs:[...root.querySelectorAll('input,textarea,select')].map(e=>({type:e.type||e.tagName,name:e.name||e.id||e.getAttribute('aria-label'),
  checked:e.checked??null,value:(e.type==='checkbox'||e.type==='radio')?null:e.value,
  label:clean(e.closest('label')?.innerText||e.getAttribute('aria-label')||'')}))}}"""


def open_forms_list(page):
    page.locator('button.toolbarButton:has-text("Forms")').first.dispatch_event("click")
    page.wait_for_timeout(1500)
    item = page.locator("li.menuItem", has_text="Manage Forms").first
    if item.count() == 0:
        page.keyboard.press("Escape")
        return None
    item.dispatch_event("click")
    groups = []
    for attempt in range(3):
        for _ in range(10):
            page.wait_for_timeout(1500)
            groups = page.evaluate("[...document.querySelectorAll('[role=group]')].map(g=>g.innerText.replace(/\\s+/g,' ').trim())")
            if groups:
                break
        if groups or "/forms" not in page.url:
            break
        page.reload(wait_until="domcontentloaded")
    return groups


LOGIC_JS = """()=>{
const root=document.querySelector('[data-client-id=forms-ui-builder-wrapper]');
const t=root.innerText;const end=t.lastIndexOf('Add rule');const start=t.lastIndexOf('Field\\nLogic',end);
if(end<0||start<0)return [];
const body=t.slice(start+11,end);
let node=[...root.querySelectorAll('*')].filter(e=>e.innerText&&e.innerText.trim()==='Add rule').pop();
let parts=[];
if(node){let p=node.parentElement;while(p&&p!==root&&!/^\\s*When/.test(p.innerText||''))p=p.parentElement;
 if(p&&p!==root)parts=[...p.querySelectorAll('*')].filter(c=>!c.children.length).map(c=>(c.textContent||'').trim()).filter(Boolean)}
return [{text:body.trim(),parts}]}"""


# Details > Field tab: the control that says which sheet column the form field maps to.
DETAILS_JS = """()=>{
const root=document.querySelector('[data-client-id=forms-ui-builder-wrapper]');
const clean=t=>(t||'').replace(/\\s+/g,' ').trim();
const lab=/^(column|field maps to|maps to|mapped to|sheet column)\\s*:?$/i;
const hit=[...root.querySelectorAll('label,span,div,p,legend')].filter(e=>!e.children.length&&lab.test(clean(e.textContent)));
for(const h of hit){
 let p=h;for(let n=0;n<4&&p&&p!==root;n++,p=p.parentElement){
  const ctl=p.querySelector('input:not([type=checkbox]):not([type=radio]),select,[role=combobox],[role=button],[aria-haspopup]');
  const v=ctl?clean(ctl.value||ctl.textContent||ctl.getAttribute('aria-label')):'';
  if(v&&!lab.test(v))return {control:clean(h.textContent),value:v,
   ids:Object.fromEntries([...p.querySelectorAll('*')].flatMap(e=>[...e.attributes]).filter(a=>/^data-(?!client-id).*(id|key)$/i.test(a.name)).map(a=>[a.name,a.value]))}}}
return null}"""


def capture_field_panel(page, index, want_logic):
    """Select a field (read-only clicks only) and read its Details 'Column' mapping; if want_logic also its rules."""
    res = {"details": None, "rules": [], "error": None}
    try:
        w = page.locator('[data-client-id=field-wrapper-component]').nth(index)
        if w.locator("label").count() == 0:
            return res
        real_click(page, w.locator("label").first)
        page.wait_for_timeout(800)
        try:
            res["details"] = page.evaluate(DETAILS_JS)
        except Exception as e:
            res["error"] = "details: " + str(e)[:100]
        if want_logic:
            tab = page.get_by_role("tab", name="Logic").first
            if tab.count():
                tab.click(timeout=5000)
                page.wait_for_timeout(800)
                res["rules"] = page.evaluate(LOGIC_JS)
                page.get_by_role("tab", name="Field").first.click(timeout=5000)
    except SessionExpired:
        raise
    except Exception as e:
        res["error"] = str(e)[:150]
        if want_logic:
            res["rules"] = [{"error": res["error"]}]
    return res


def sheet_columns(permalink_id):
    f = SHEETS_DIR / f"{permalink_id}.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("columns")
    except Exception:
        return None


def capture_form_definitions(page, count, permalink, columns=None):
    defs = []
    for i in range(count):
        d = {"index": i}
        try:
            if i:
                open_sheet(page, permalink)
                open_forms_list(page)
            page.locator("[role=group]").nth(i).click()
            page.wait_for_selector('[data-client-id="forms-ui-builder-wrapper"] [data-client-id="field-wrapper-component"]',
                                   timeout=60000)
            m = re.search(r"/forms/(\d+)/edit", page.url)
            d["form_id"] = m.group(1) if m else None
            if m:  # a direct load renders the full field list reliably
                page.goto(page.url, wait_until="domcontentloaded")
                page.wait_for_selector('[data-client-id="field-wrapper-component"]', timeout=90000)
            stable, last = 0, -1
            for _ in range(40):
                cnt = page.evaluate("document.querySelectorAll('[data-client-id=field-wrapper-component]').length")
                stable = stable + 1 if cnt == last else 0
                last = cnt
                if stable >= 4:
                    break
                page.wait_for_timeout(1500)
            d.update(page.evaluate(FORM_JS))
            for f in d.get("fields", []):
                if f.get("is_divider") or not f.get("label"):
                    continue
                p = capture_field_panel(page, f["index"], bool(f.get("has_logic")))
                if f.get("has_logic"):
                    f["logic_rules"] = p["rules"]
                det = p["details"]
                if det and det.get("value"):
                    f["column_name"] = det["value"]
                    if det["value"].strip().lower() != f["label"].strip().lower():
                        f["column_label"] = det["value"]  # importer matches columns by column_label first
                    f["details_ids"] = det.get("ids") or {}
                if p["error"]:
                    f["identity_error"] = p["error"]
            enrich_definition(d, columns)
            page.locator('[data-client-id="tab_Settings"]').click()
            page.wait_for_timeout(1500)
            d["settings"] = page.evaluate(SETTINGS_JS)
        except SessionExpired:
            raise
        except Exception as e:
            d["error"] = str(e)[:200]
        defs.append(d)
    return defs


def capture_forms(page, permalink, columns=None):
    groups = open_forms_list(page)
    if groups is None:
        return {"forms": [], "note": "no manage forms item"}
    forms = []
    for raw in groups:
        m = re.match(r"(.*?)\s+(\d+)\s+submissions?\s+(Active|Inactive)\s*$", raw)
        forms.append({"name": m.group(1), "submissions": int(m.group(2)), "status": m.group(3), "raw": raw}
                     if m else {"raw": raw})
    return {"forms": forms, "definitions": capture_form_definitions(page, len(forms), permalink, columns) if forms else []}

# ---------------------------------------------------------------- orchestration
def capture_sheet(page, sid, name, permalink):
    out = {"sheet_id": sid, "sheet": name, "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "capture_errors": []}
    open_sheet(page, permalink)
    for key, fn in (("cf", capture_cf), ("workflows", capture_workflows), ("forms", capture_forms)):
        try:
            if key != "cf":
                open_sheet(page, permalink)
            r = fn(page, permalink, sheet_columns(sid)) if key == "forms" else fn(page)
        except SessionExpired:
            raise
        except Exception as e:  # keep partial results
            out["capture_errors"].append(f"{key}: {str(e)[:200]}")
            r = {}
        if key == "workflows":
            out["workflow_count"] = r.get("count")
            out["workflows"] = r.get("workflows", [])
            if r.get("parsed_ok") is False:
                out["capture_errors"].append("workflows: parsed count != menu count")
        elif key == "cf":
            out["conditional_formatting_rules"] = r.get("rules", [])
            out["conditional_formatting_rule_count"] = len(out["conditional_formatting_rules"])
            out["conditional_formatting_styles"] = r.get("styles", [])
            if r.get("error"):
                out["capture_errors"].append("cf: " + r["error"])
        else:
            out["forms"] = r.get("forms", [])
            out["form_definitions"] = r.get("definitions", [])
    return out


def build_targets(ws, out_dir):
    rows = []
    for f in sorted((out_dir / "sheets").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        rows.append({"id": d["id"], "name": d["name"], "permalink": d["permalink"]})
    dest = out_dir / "ui_targets.csv"
    with open(dest, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "name", "permalink"])
        w.writeheader()
        w.writerows(rows)
    log(f"{len(rows)} targets -> {dest}")


def run(targets, out_dir, force, limit, retries, shard=None):
    rows = list(csv.DictReader(open(targets, encoding="utf-8")))
    todo = [r for r in rows if force or not (out_dir / f"ui_capture_{r['id']}.json").exists()]
    if limit:
        todo = todo[:limit]
    if shard:
        k, n = (int(x) for x in shard.split("/"))
        todo = [r for i, r in enumerate(todo) if i % n == k]
    log(f"{len(todo)} of {len(rows)} sheets to capture")
    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(storage_state=str(STATE), viewport=VIEWPORT, user_agent=USER_AGENT)
        ctx.set_default_timeout(30000)
        page = ctx.new_page()
        page.on("dialog", lambda d: d.accept())
        for n, r in enumerate(todo, 1):
            for attempt in range(1, retries + 1):
                try:
                    res = capture_sheet(page, r["id"], r["name"], r["permalink"])
                    (out_dir / f"ui_capture_{r['id']}.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
                    try:  # keep the session fresh: the server may extend it on activity
                        ctx.storage_state(path=str(STATE))
                    except Exception:
                        pass
                    log(f"[{n}/{len(todo)}] {r['id']} {r['name']}: wf={res.get('workflow_count')} "
                        f"cf={res.get('conditional_formatting_rule_count')} forms={len(res.get('forms', []))} "
                        f"errors={len(res['capture_errors'])}")
                    break
                except SessionExpired:
                    log("Session expired - run scripts\\ui_login.py")
                    browser.close()
                    return 3
                except Exception as e:
                    log(f"[{n}/{len(todo)}] {r['id']} attempt {attempt} failed: {str(e)[:150]}")
                    with open(out_dir / "ui_errors.log", "a", encoding="utf-8") as fh:
                        fh.write(f"{time.strftime('%F %T')}\t{r['id']}\t{attempt}\t{str(e)[:300]}\n")
                    if attempt == retries:
                        failed += 1
                    else:
                        page.wait_for_timeout(5000)
            page.wait_for_timeout(1000)
        browser.close()
    return 2 if failed else 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("targets")
    t.add_argument("--workspace-id", required=True)
    t.add_argument("--root", default="sample_export")
    r = sub.add_parser("run")
    r.add_argument("--targets", required=True)
    r.add_argument("--force", action="store_true")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--retries", type=int, default=3)
    r.add_argument("--shard", help="k/n: process every n-th pending sheet starting at k (run n workers in parallel)")
    e = sub.add_parser("enrich", help="offline: add field/rule identities to existing captures (no browser)")
    e.add_argument("--captures", required=True, help="dir with ui_capture_*.json")
    e.add_argument("--sheets", help="dir with API sheet JSON (columns); default <captures>/../sheets")
    e.add_argument("--write", action="store_true", help="rewrite the capture files (default: dry run, stats only)")
    a = ap.parse_args()
    if a.cmd == "enrich":
        cap = Path(a.captures)
        sheets = Path(a.sheets) if a.sheets else cap.parent / "sheets"
        defs = []
        for f in sorted(cap.glob("ui_capture_*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            if not d.get("form_definitions"):
                continue
            try:
                cols = json.loads((sheets / f"{d['sheet_id']}.json").read_text(encoding="utf-8")).get("columns")
            except Exception:
                cols = None
            for fd in d["form_definitions"]:
                enrich_definition(fd, cols)
            defs += d["form_definitions"]
            if a.write:
                f.write_text(json.dumps(d, indent=1), encoding="utf-8")
        print(json.dumps(identity_stats(defs)))
        return 0
    global SHEETS_DIR
    if a.cmd == "run":
        SHEETS_DIR = Path(a.targets).parent / "sheets"
    if a.cmd == "targets":
        build_targets(a.workspace_id, Path(a.root) / a.workspace_id)
        return 0
    if not STATE.exists():
        log("No saved session - run scripts\\ui_login.py first")
        return 3
    return run(a.targets, Path(a.targets).parent, a.force, a.limit, a.retries, a.shard)


if __name__ == "__main__":
    sys.exit(main())
