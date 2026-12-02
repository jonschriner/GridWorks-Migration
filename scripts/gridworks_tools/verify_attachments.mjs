import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, existsSync } from 'node:fs';
const base = 'http://localhost:3055/api';
const h = { 'x-dev-user': 'mark.chapman@hdrinc.com' };
const srcDir = process.argv[2]; // sample_export\<ws>\attachments\files
const ws = await (await fetch(base + '/workspaces', { headers: h })).json();
let checked = 0, bad = 0, missing = 0;
for (const s of ws[0].sheets) {
  const d = await (await fetch(`${base}/sheets/${s.id}`, { headers: h })).json();
  for (const r of d.rows.filter((x) => x.attachmentCount > 0)) {
    const list = await (await fetch(`${base}/sheets/${s.id}/rows/${r.id}/attachments`, { headers: h })).json();
    for (const a of list) {
      const res = await fetch(`${base}/sheets/${s.id}/attachments/${a.id}/download`, { headers: h });
      if (!res.ok) { bad++; console.log('FAIL', res.status, a.fileName); continue; }
      const buf = Buffer.from(await res.arrayBuffer());
      checked++;
      if (buf.length !== a.sizeBytes && a.sizeBytes != null) { bad++; console.log('SIZE', a.fileName, buf.length, a.sizeBytes); }
    }
  }
}
console.log({ checked, bad });
