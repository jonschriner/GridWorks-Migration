const base = 'http://localhost:3055/api';
const user = process.argv[2];
const h = { 'x-dev-user': user };
const get = async (p) => {
  const r = await fetch(base + p, { headers: h });
  if (!r.ok) throw new Error(`${p} -> ${r.status} ${(await r.text()).slice(0, 200)}`);
  return r;
};
const ws = await (await get('/workspaces')).json();
console.log('workspaces', ws.map((w) => `${w.name} (${w.sheets?.length ?? '?'} sheets)`));
const sheets = ws.flatMap((w) => w.sheets ?? []);
let rows = 0, errCells = 0, attach = 0;
for (const s of sheets) {
  const t = Date.now();
  const d = await (await get(`/sheets/${s.id}`)).json();
  rows += d.rows.length;
  const formulaCols = d.columns.filter((c) => c.formula).length;
  let errs = 0;
  for (const r of d.rows) for (const v of Object.values(r.cells ?? {})) {
    const val = v && typeof v === 'object' && 'value' in v ? v.value : v;
    if (typeof val === 'string' && /^#[A-Z/?]+!?$/.test(val)) errs++;
  }
  errCells += errs;
  console.log(String(d.rows.length).padStart(5), 'rows', String(d.columns.length).padStart(3), 'cols', String(formulaCols).padStart(2), 'formula cols', String(errs).padStart(4), 'error cells', `${Date.now() - t}ms`, s.name);
}
console.log('total rows', rows, 'error cells', errCells);
