import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  computeSheet,
  evaluateFormula,
  parseFormula,
  referencedColumns,
  renameColumnInFormula,
  validateFormula,
  FormulaSyntaxError,
  type EngineColumn,
  type EngineRow,
} from '../index.js';

const ev = (f: string, v: Record<string, string | number | boolean | null> = {}) => evaluateFormula(f, v, { today: '2026-01-15' });

describe('formula parser', () => {
  it('parses precedence correctly', () => {
    assert.equal(ev('1 + 2 * 3'), 7);
    assert.equal(ev('(1 + 2) * 3'), 9);
    assert.equal(ev('2 ^ 3 ^ 1'), 8);
    assert.equal(ev('-2 * 3'), -6);
    assert.equal(ev('10 - 4 - 3'), 3);
    assert.equal(ev('8 / 4 / 2'), 1);
  });
  it('accepts a leading = and whitespace', () => {
    assert.equal(ev('=  1+1 '), 2);
  });
  it('parses strings with escaped quotes and concatenation', () => {
    assert.equal(ev('"a""b" & "c"'), 'a"bc');
  });
  it('throws FormulaSyntaxError on bad syntax', () => {
    assert.throws(() => parseFormula('1 +'), FormulaSyntaxError);
    assert.throws(() => parseFormula('SUM(1, 2'), FormulaSyntaxError);
    assert.throws(() => parseFormula('[Cost'), FormulaSyntaxError);
    assert.throws(() => parseFormula('Cost * 2'), FormulaSyntaxError);
    assert.throws(() => parseFormula(''), FormulaSyntaxError);
    assert.throws(() => parseFormula('1 $ 2'), FormulaSyntaxError);
  });
  it('lists referenced columns', () => {
    assert.deepEqual(referencedColumns('[Cost]*[Qty] + [cost]'), ['Cost', 'Qty']);
  });
  it('supports Smartsheet @row suffix', () => {
    assert.equal(ev('[Cost]@row * [Qty]@row', { Cost: 2, Qty: 5 }), 10);
  });
});

describe('formula evaluation: scalar', () => {
  it('multiplies same-row columns by name', () => {
    assert.equal(ev('[Cost]*[Qty]', { Cost: 12.5, Qty: 4 }), 50);
  });
  it('column names are case-insensitive and may contain spaces/symbols', () => {
    assert.equal(ev('[unit cost ($)] * 2', { 'Unit Cost ($)': 3 }), 6);
  });
  it('treats blanks as zero in arithmetic', () => {
    assert.equal(ev('[A] + 1', { A: null }), 1);
  });
  it('coerces numeric strings', () => {
    assert.equal(ev('[A] * 2', { A: '21' }), 42);
  });
  it('returns #VALUE for non-numeric text in arithmetic', () => {
    assert.equal(ev('[A] * 2', { A: 'abc' }), '#VALUE');
  });
  it('"+" joins text when either side is non-numeric text (Smartsheet)', () => {
    assert.equal(ev('[A] + " Hrs." + [B]', { A: 20, B: 'x' }), '20 Hrs.x');
    assert.equal(ev('[D] + " - " + [N]', { D: '2026-01-02', N: 'n' }), '2026-01-02 - n');
  });
  it('blank + blank and blank - blank stay blank', () => {
    assert.equal(ev('[A] + [B]', { A: null, B: '' }), null);
    assert.equal(ev('[A] - [B]', { A: null, B: null }), null);
  });
  it('blank dates: relational ops are false and subtraction is blank', () => {
    assert.equal(ev('[A] < TODAY()', { A: null }), false);
    assert.equal(ev('[A] - [B]', { A: '2026-01-10', B: null }), null);
  });
  it('TODAY(n) offsets by n days', () => {
    assert.equal(ev('TODAY(1)'), '2026-01-16');
    assert.equal(ev('TODAY(-15)'), '2025-12-31');
  });
  it('trims whitespace on text results', () => {
    assert.equal(ev('[A] + " - " + [B]', { A: null, B: 'x' }), '- x');
  });
  it('returns #DIV/0 for division by zero', () => {
    assert.equal(ev('1 / 0'), '#DIV/0');
    assert.equal(ev('[A] / [B]', { A: 1, B: null }), '#DIV/0');
  });
  it('trims floating point noise', () => {
    assert.equal(ev('0.1 + 0.2'), 0.3);
  });
  it('IF with comparison operators', () => {
    assert.equal(ev('IF([Pct] >= 1, "Done", "Open")', { Pct: 1 }), 'Done');
    assert.equal(ev('IF([Pct] >= 1, "Done", "Open")', { Pct: 0.5 }), 'Open');
    assert.equal(ev('IF([A] <> [B], 1, 0)', { A: 1, B: 2 }), 1);
    assert.equal(ev('IF([A] != [B], 1, 0)', { A: 2, B: 2 }), 0);
    assert.equal(ev('IF([A] < 3, "lt")', { A: 5 }), null);
    assert.equal(ev('[A] <= 5', { A: 5 }), true);
    assert.equal(ev('[A] > 5', { A: 5 }), false);
  });
  it('compares text case-insensitively', () => {
    assert.equal(ev('[Status] = "complete"', { Status: 'Complete' }), true);
  });
  it('blank equals empty string', () => {
    assert.equal(ev('[A] = ""', { A: null }), true);
    assert.equal(ev('ISBLANK([A])', { A: null }), true);
    assert.equal(ev('ISBLANK([A])', { A: 'x' }), false);
  });
  it('IF only evaluates the chosen branch', () => {
    assert.equal(ev('IF([B] = 0, 0, [A] / [B])', { A: 1, B: 0 }), 0);
  });
  it('ROUND with and without digits', () => {
    assert.equal(ev('ROUND(2.345, 2)'), 2.35);
    assert.equal(ev('ROUND(2.5)'), 3);
    assert.equal(ev('ROUND(-2.5)'), -3);
    assert.equal(ev('ROUND(1234.5, -2)'), 1200);
    assert.equal(ev('ROUND([Cost] * [Qty], 1)', { Cost: 1.234, Qty: 3 }), 3.7);
  });
  it('AND / OR / NOT / ABS / INT / LEN / UPPER / LOWER', () => {
    assert.equal(ev('AND(TRUE, 1, "x")'), true);
    assert.equal(ev('OR(FALSE, 0)'), false);
    assert.equal(ev('NOT([Done])', { Done: true }), false);
    assert.equal(ev('ABS(-3)'), 3);
    assert.equal(ev('INT(3.9)'), 3);
    assert.equal(ev('LEN("abc")'), 3);
    assert.equal(ev('UPPER("abc") & LOWER("DEF")'), 'ABCdef');
  });
  it('checkbox booleans work in arithmetic and IF', () => {
    assert.equal(ev('[Done] * 10', { Done: true }), 10);
    assert.equal(ev('IF([Done], "Y", "N")', { Done: false }), 'N');
  });
  it('IFERROR and ISERROR', () => {
    assert.equal(ev('IFERROR(1/0, -1)'), -1);
    assert.equal(ev('ISERROR(1/0)'), true);
    assert.equal(ev('IFERROR(5, -1)'), 5);
  });
  it('unknown functions give #NAME? and unknown columns give #REF', () => {
    assert.equal(ev('FOO(1)'), '#NAME?');
    assert.equal(ev('[Nope] + 1'), '#REF');
  });
  it('errors propagate through operators and functions', () => {
    assert.equal(ev('ROUND(1/0, 2) + 1'), '#DIV/0');
    assert.equal(ev('SUM(1, 1/0)'), '#DIV/0');
  });
  it('date arithmetic and NETDAYS', () => {
    assert.equal(ev('[End] - [Start]', { Start: '2026-01-01', End: '2026-01-11' }), 10);
    assert.equal(ev('[Start] + 30', { Start: '2026-01-01' }), '2026-01-31');
    assert.equal(ev('[Start] - 1', { Start: '2026-03-01' }), '2026-02-28');
    assert.equal(ev('NETDAYS([Start], [End])', { Start: '2026-01-01', End: '2026-01-01' }), 1);
    assert.equal(ev('NETDAYS([Start], [End])', { Start: '2026-01-01', End: '2026-01-10' }), 10);
    assert.equal(ev('NETDAYS([Start], [End])', { Start: null, End: '2026-01-10' }), null);
    assert.equal(ev('NETDAYS([Start], [End])', { Start: 'x', End: '2026-01-10' }), '#VALUE');
    assert.equal(ev('[End] > [Start]', { Start: '2026-01-01', End: '2026-02-01' }), true);
    assert.equal(ev('TODAY()'), '2026-01-15');
    assert.equal(ev('DATE(2026, 2, 30)'), '2026-03-02');
  });
  it('aggregates over scalar args', () => {
    assert.equal(ev('SUM(1, 2, 3)'), 6);
    assert.equal(ev('AVG(2, 4)'), 3);
    assert.equal(ev('AVERAGE(2, 4, "x")'), 3);
    assert.equal(ev('MIN(5, 2, 9)'), 2);
    assert.equal(ev('MAX(5, 2, 9)'), 9);
    assert.equal(ev('COUNT(1, "", "a")'), 2);
    assert.equal(ev('AVG()'), '#DIV/0');
  });
  it('a range in scalar position is an error', () => {
    assert.equal(ev('CHILDREN() + 1'), '#ERROR');
  });
});

/** Build a small 3-level project: phase -> tasks -> subtasks */
function projectSheet() {
  const columns: EngineColumn[] = [
    { id: 'name', name: 'Task', type: 'text' },
    { id: 'start', name: 'Start', type: 'date' },
    { id: 'end', name: 'End', type: 'date' },
    { id: 'dur', name: 'Duration', type: 'formula', formula: 'NETDAYS([Start], [End])' },
    { id: 'pct', name: '% Complete', type: 'percent' },
    { id: 'cost', name: 'Cost', type: 'number' },
    { id: 'qty', name: 'Qty', type: 'number' },
    { id: 'total', name: 'Total', type: 'formula', formula: 'IF(COUNT(CHILDREN()) > 0, SUM(CHILDREN()), [Cost] * [Qty])' },
    { id: 'avg', name: 'Avg Total', type: 'formula', formula: 'IF(HASCHILDREN(), AVG(CHILDREN([Total])), "")' },
    { id: 'cnt', name: 'Kids', type: 'formula', formula: 'COUNT(CHILDREN([Task]))' },
    { id: 'pstart', name: 'Parent Start', type: 'formula', formula: 'PARENT([Start])' },
  ];
  const rows: EngineRow[] = [
    { id: 'P', parentId: null, cells: { name: 'Phase', start: '=MIN(CHILDREN())', end: '=MAX(CHILDREN())', pct: '=CALCPERCENT(CHILDREN(), CHILDREN([Duration]))' } },
    { id: 'T1', parentId: 'P', cells: { name: 'Task 1', start: '2026-01-01', end: '2026-01-10', pct: 1, cost: 10, qty: 2 } },
    { id: 'T2', parentId: 'P', cells: { name: 'Task 2', start: '=MIN(CHILDREN())', end: '=MAX(CHILDREN())', pct: '=CALCPERCENT(CHILDREN(), CHILDREN([Duration]))' } },
    { id: 'S1', parentId: 'T2', cells: { name: 'Sub 1', start: '2026-01-05', end: '2026-01-09', pct: 0.5, cost: 5, qty: 1 } },
    { id: 'S2', parentId: 'T2', cells: { name: 'Sub 2', start: '2026-01-11', end: '2026-01-25', pct: 0, cost: 7, qty: 3 } },
  ];
  return { columns, rows };
}

describe('formula evaluation: hierarchy', () => {
  const { columns, rows } = projectSheet();
  const v = computeSheet(columns, rows, { today: '2026-01-15' });

  it('SUM(CHILDREN()) rolls up recursively through formula children', () => {
    assert.equal(v.get('S1')!.total, 5);
    assert.equal(v.get('S2')!.total, 21);
    assert.equal(v.get('T2')!.total, 26);
    assert.equal(v.get('T1')!.total, 20);
    assert.equal(v.get('P')!.total, 46);
  });
  it('MIN/MAX(CHILDREN()) on dates return dates, through nested parents', () => {
    assert.equal(v.get('T2')!.start, '2026-01-05');
    assert.equal(v.get('T2')!.end, '2026-01-25');
    assert.equal(v.get('P')!.start, '2026-01-01');
    assert.equal(v.get('P')!.end, '2026-01-25');
  });
  it('formula column depends on cell formulas (Duration of parent rows)', () => {
    assert.equal(v.get('T2')!.dur, 21);
    assert.equal(v.get('P')!.dur, 25);
  });
  it('CALCPERCENT weights children by duration', () => {
    // T2: (0.5*5 + 0*15) / 20 = 0.125
    assert.equal(v.get('T2')!.pct, 0.125);
    // P: (1*10 + 0.125*21) / 31
    assert.equal(v.get('P')!.pct, parseFloat(((10 + 0.125 * 21) / 31).toPrecision(12)));
  });
  it('AVG and COUNT of CHILDREN([Col])', () => {
    assert.equal(v.get('P')!.avg, 23);
    assert.equal(v.get('P')!.cnt, 2);
    assert.equal(v.get('T2')!.cnt, 2);
    assert.equal(v.get('S1')!.cnt, 0);
    assert.equal(v.get('S1')!.avg, '');
  });
  it('MIN/MAX of numeric children', () => {
    const cols: EngineColumn[] = [
      { id: 'n', name: 'N', type: 'number' },
    ];
    const r: EngineRow[] = [
      { id: 'a', parentId: null, cells: { n: '=MAX(CHILDREN())' } },
      { id: 'b', parentId: 'a', cells: { n: 3 } },
      { id: 'c', parentId: 'a', cells: { n: 11 } },
      { id: 'd', parentId: null, cells: { n: '=MIN(CHILDREN())' } },
      { id: 'e', parentId: 'd', cells: { n: 4 } },
      { id: 'f', parentId: 'd', cells: { n: null } },
      { id: 'g', parentId: 'd', cells: { n: -2 } },
    ];
    const out = computeSheet(cols, r);
    assert.equal(out.get('a')!.n, 11);
    assert.equal(out.get('d')!.n, -2);
  });
  it('PARENT([Col]) reads the parent row; top-level rows get blank', () => {
    assert.equal(v.get('S1')!.pstart, '2026-01-05');
    assert.equal(v.get('T1')!.pstart, '2026-01-01');
    assert.equal(v.get('P')!.pstart, null);
  });
  it('CALCPERCENT without weights is a simple average; all-zero weights fall back to average', () => {
    const cols: EngineColumn[] = [
      { id: 'p', name: 'Pct', type: 'percent' },
      { id: 'w', name: 'W', type: 'number' },
    ];
    const r: EngineRow[] = [
      { id: 'a', parentId: null, cells: { p: '=CALCPERCENT(CHILDREN())', w: '=CALCPERCENT(CHILDREN([Pct]), CHILDREN())' } },
      { id: 'b', parentId: 'a', cells: { p: 1, w: 0 } },
      { id: 'c', parentId: 'a', cells: { p: 0.5, w: 0 } },
      { id: 'd', parentId: null, cells: { p: '=CALCPERCENT(CHILDREN())' } },
    ];
    const out = computeSheet(cols, r);
    assert.equal(out.get('a')!.p, 0.75);
    assert.equal(out.get('a')!.w, 0.75);
    assert.equal(out.get('d')!.p, null);
  });
  it('supports 7 levels of nesting', () => {
    const cols: EngineColumn[] = [{ id: 'n', name: 'N', type: 'number' }];
    const r: EngineRow[] = [];
    for (let i = 0; i < 7; i++) r.push({ id: `L${i}`, parentId: i ? `L${i - 1}` : null, cells: { n: '=SUM(CHILDREN())' } });
    r.push({ id: 'leafA', parentId: 'L6', cells: { n: 2 } });
    r.push({ id: 'leafB', parentId: 'L6', cells: { n: 3 } });
    assert.equal(computeSheet(cols, r).get('L0')!.n, 5);
  });
});

describe('formula evaluation: errors and cycles', () => {
  it('detects self-reference in a column formula', () => {
    const cols: EngineColumn[] = [{ id: 'a', name: 'A', type: 'formula', formula: '[A] + 1' }];
    const out = computeSheet(cols, [{ id: 'r', parentId: null, cells: {} }]);
    assert.equal(out.get('r')!.a, '#CIRCULAR');
  });
  it('detects mutual column references', () => {
    const cols: EngineColumn[] = [
      { id: 'a', name: 'A', type: 'formula', formula: '[B] + 1' },
      { id: 'b', name: 'B', type: 'formula', formula: '[A] * 2' },
      { id: 'c', name: 'C', type: 'number' },
      { id: 'd', name: 'D', type: 'formula', formula: '[C] * 2' },
    ];
    const out = computeSheet(cols, [{ id: 'r', parentId: null, cells: { c: 4 } }]);
    assert.equal(out.get('r')!.a, '#CIRCULAR');
    assert.equal(out.get('r')!.b, '#CIRCULAR');
    assert.equal(out.get('r')!.d, 8, 'unrelated cells still compute');
  });
  it('detects cycles across rows (child uses PARENT, parent sums CHILDREN)', () => {
    const cols: EngineColumn[] = [{ id: 'n', name: 'N', type: 'number' }];
    const r: EngineRow[] = [
      { id: 'p', parentId: null, cells: { n: '=SUM(CHILDREN())' } },
      { id: 'c', parentId: 'p', cells: { n: '=PARENT() + 1' } },
    ];
    const out = computeSheet(cols, r);
    assert.equal(out.get('p')!.n, '#CIRCULAR');
    assert.equal(out.get('c')!.n, '#CIRCULAR');
  });
  it('unparseable cell formulas show #UNPARSEABLE without breaking others', () => {
    const cols: EngineColumn[] = [
      { id: 'a', name: 'A', type: 'number' },
      { id: 'b', name: 'B', type: 'formula', formula: '[A] * 2' },
    ];
    const out = computeSheet(cols, [
      { id: 'r1', parentId: null, cells: { a: '=1 +' } },
      { id: 'r2', parentId: null, cells: { a: 3 } },
    ]);
    assert.equal(out.get('r1')!.a, '#UNPARSEABLE');
    assert.equal(out.get('r1')!.b, '#UNPARSEABLE');
    assert.equal(out.get('r2')!.b, 6);
  });
  it('CHILDREN() with a non-reference argument is #ERROR; unknown column is #REF', () => {
    assert.equal(ev('SUM(CHILDREN(1))'), '#ERROR');
    assert.equal(ev('SUM(CHILDREN([Nope]))'), '#REF');
  });
  it('handles large flat sheets quickly', () => {
    const cols: EngineColumn[] = [
      { id: 'c', name: 'Cost', type: 'number' },
      { id: 'q', name: 'Qty', type: 'number' },
      { id: 't', name: 'Total', type: 'formula', formula: '[Cost]*[Qty]' },
    ];
    const r: EngineRow[] = [{ id: 'root', parentId: null, cells: {} }];
    for (let i = 0; i < 5000; i++) r.push({ id: `r${i}`, parentId: 'root', cells: { c: i, q: 2 } });
    r[0].cells.c = '=SUM(CHILDREN([Total]))';
    const t0 = Date.now();
    const out = computeSheet(cols, r);
    assert.equal(out.get('r10')!.t, 20);
    assert.equal(out.get('root')!.c, 2 * (4999 * 5000) / 2);
    assert.ok(Date.now() - t0 < 2000);
  });
});

describe('formula tooling', () => {
  it('validateFormula reports unknown columns and functions', () => {
    assert.equal(validateFormula('[Cost]*[Qty]', ['Cost', 'Qty']), null);
    assert.match(validateFormula('[Cost]*[Nope]', ['Cost'])!, /Unknown column \[Nope\]/);
    assert.match(validateFormula('FOO([Cost])', ['Cost'])!, /Unknown function FOO/);
    assert.ok(validateFormula('[Cost] *', ['Cost']));
  });
  it('renameColumnInFormula rewrites references but not string literals', () => {
    assert.equal(
      renameColumnInFormula('IF([cost] > 0, "[Cost]", SUM(CHILDREN([Cost])))', 'Cost', 'Unit Cost'),
      'IF([Unit Cost] > 0, "[Cost]", SUM(CHILDREN([Unit Cost])))',
    );
  });
});
