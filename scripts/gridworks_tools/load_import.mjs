import { readFile } from 'node:fs/promises';
import { createDb } from './dist/db/index.js';
import { migrate } from './dist/db/migrate.js';

const [dataDir, ...files] = process.argv.slice(2);
const db = await createDb({ pgliteDataDir: dataDir });
await migrate(db, undefined, () => {});

function* statements(text) {
  let buf = '';
  let quotes = 0;
  for (const line of text.split('\n')) {
    if (!buf && (line.startsWith('--') || !line.trim())) continue;
    buf += (buf ? '\n' : '') + line;
    for (let i = line.indexOf("'"); i !== -1; i = line.indexOf("'", i + 1)) quotes++;
    if (quotes % 2 === 0 && line.trimEnd().endsWith(';')) {
      const s = buf.trim();
      buf = '';
      quotes = 0;
      if (s !== 'BEGIN;' && s !== 'COMMIT;') yield s;
    }
  }
}

for (const f of files) {
  const t = Date.now();
  let n = 0;
  await db.tx(async (q) => {
    for (const s of statements(await readFile(f, 'utf8'))) {
      try {
        await q.exec(s);
      } catch (e) {
        console.log('FAILED statement', n, e.message, '\n', s.slice(0, 200));
        throw e;
      }
      n++;
    }
  });
  console.log(`loaded ${f}: ${n} statements in ${Date.now() - t}ms`);
}
for (const t of ['users', 'workspaces', 'sheets', 'sheet_columns', 'sheet_rows', 'shares', 'comments', 'attachments', 'summary_fields', 'import_artifacts']) {
  try {
    const r = await db.query(`select count(*)::int n from ${t}`);
    console.log(t.padEnd(18), r[0].n);
  } catch (e) {
    console.log(t.padEnd(18), 'ERR', e.message);
  }
}
await db.close();
