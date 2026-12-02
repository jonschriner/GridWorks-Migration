import { readFileSync, readdirSync } from 'node:fs';
const base = 'http://localhost:3055/api';
const h = { 'x-dev-user': 'mark.chapman@hdrinc.com' };
const dir = process.argv[2];
const src = {};
for (const f of readdirSync(dir)) {
  if (!f.endsWith('.json')) continue;
  const d = JSON.parse(readFileSync(`${dir}\\${f}`, 'utf8'));
  if (d.name) src[d.id] = d;
}
const ws = await (await fetch(base + '/workspaces', { headers: h })).json();
const norm = (v) => {
  if (v && typeof v === 'object' && 'value' in v) v = v.value;
  if (v === null || v === undefined || v === '') return '';
  if (typeof v === 'number') return String(Math.round(v * 1e6) / 1e6);
  return String(v);
};
for (const s of ws[0].sheets) {
  const d = await (await fetch(`${base}/sheets/${s.id}`, { headers: h })).json();
  const sd = Object.values(src).find((x) => x.name === s.name && x.rows.length === d.rows.length);
  if (!sd) { console.log('no source match', s.name); continue; }
  const srcCols = new Map(sd.columns.map((c) => [c.title, c]));
  const fcols = d.columns.filter((c) => c.formula);
  for (const c of fcols) {
    const sc = sd.columns.find((x) => x.title === c.name);
    let ok = 0, bad = 0, ex = null;
    d.rows.forEach((r, i) => {
      const sr = sd.rows[i];
      const scell = sr.cells.find((x) => x.columnId === sc.id) ?? {};
      const a = norm(r.values?.[c.id] ?? r.cells?.[c.id]);
      const b = norm(scell.value ?? '');
      if (a === b) ok++; else { bad++; ex ??= { row: sr.rowNumber, gw: a, ss: b }; }
    });
    console.log(`${bad ? 'DIFF' : 'ok  '} ${s.name} :: ${c.name}  ${ok}/${ok + bad}  ${ex ? JSON.stringify(ex) : ''}  =${c.formula.slice(0, 70)}`);
  }
}
