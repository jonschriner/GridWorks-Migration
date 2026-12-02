import type { CellRaw, CellValue, ColumnType } from '../types.js';
import { FormulaSyntaxError, parseFormula, type Node } from './parser.js';

export type ErrorCode = '#CIRCULAR' | '#ERROR' | '#DIV/0' | '#REF' | '#NAME?' | '#VALUE' | '#UNPARSEABLE';
export const ERROR_CODES: ErrorCode[] = ['#CIRCULAR', '#ERROR', '#DIV/0', '#REF', '#NAME?', '#VALUE', '#UNPARSEABLE'];

export function isErrorValue(v: unknown): v is ErrorCode {
  return typeof v === 'string' && (ERROR_CODES as string[]).includes(v);
}

class FErr {
  constructor(public readonly code: ErrorCode) {}
}
type Scalar = number | string | boolean | null;
interface Range {
  range: (Scalar | FErr)[];
}
type Val = Scalar | FErr | Range;

const isRange = (v: Val): v is Range => typeof v === 'object' && v !== null && 'range' in v;
const isErr = (v: unknown): v is FErr => v instanceof FErr;

export interface EngineColumn {
  id: string;
  name: string;
  type: ColumnType;
  formula?: string | null;
}
export interface EngineRow {
  id: string;
  parentId: string | null;
  cells: Record<string, CellRaw | undefined>;
}
export interface ComputeOptions {
  /** ISO date used for TODAY(); defaults to the current UTC date. */
  today?: string;
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const isDate = (v: unknown): v is string => typeof v === 'string' && DATE_RE.test(v);
const DAY_MS = 86_400_000;
const dateToDays = (d: string) => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / DAY_MS;
const daysToDate = (n: number) => new Date(Math.round(n) * DAY_MS).toISOString().slice(0, 10);

function toNumber(v: Scalar): number | FErr {
  if (typeof v === 'number') return v;
  if (typeof v === 'boolean') return v ? 1 : 0;
  if (v === null || v === '') return 0;
  const n = Number(v);
  return Number.isFinite(n) ? n : new FErr('#VALUE');
}
function toBool(v: Scalar): boolean {
  if (typeof v === 'boolean') return v;
  if (typeof v === 'number') return v !== 0;
  if (v === null) return false;
  const s = v.trim().toLowerCase();
  return s !== '' && s !== 'false' && s !== '0';
}
function toText(v: Scalar): string {
  if (v === null) return '';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  return String(v);
}
function isBlank(v: Scalar | FErr): boolean {
  return v === null || v === '';
}
function numericLike(v: Scalar): boolean {
  return typeof v === 'number' || typeof v === 'boolean' || (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v)));
}

function compare(a: Scalar, b: Scalar): number {
  if (a === null && b === null) return 0;
  if (isDate(a) && isDate(b)) return a < b ? -1 : a > b ? 1 : 0;
  if (a === null) a = typeof b === 'number' ? 0 : typeof b === 'boolean' ? false : '';
  if (b === null) b = typeof a === 'number' ? 0 : typeof a === 'boolean' ? false : '';
  if (typeof a === 'boolean' && typeof b === 'boolean') return Number(a) - Number(b);
  if (numericLike(a) && numericLike(b) && typeof a !== 'boolean' && typeof b !== 'boolean') {
    return Math.sign(Number(a) - Number(b));
  }
  const sa = toText(a).toLowerCase();
  const sb = toText(b).toLowerCase();
  return sa < sb ? -1 : sa > sb ? 1 : 0;
}

/** Flatten arguments (scalars and ranges); returns the first error encountered. */
function flatten(args: Val[]): (Scalar)[] | FErr {
  const out: Scalar[] = [];
  for (const a of args) {
    if (isErr(a)) return a;
    if (isRange(a)) {
      for (const x of a.range) {
        if (isErr(x)) return x;
        out.push(x);
      }
    } else out.push(a);
  }
  return out;
}
const numbersOf = (vals: Scalar[]) =>
  vals.filter((v) => typeof v === 'number' || (typeof v === 'string' && numericLike(v) && !isDate(v))).map(Number);

function roundTo(n: number, digits: number): number {
  // Half away from zero (Excel/Smartsheet semantics), tolerant of binary representation (2.345 -> 2.35).
  const f = Math.pow(10, digits);
  const x = (Math.sign(n) * Math.round(parseFloat((Math.abs(n) * f).toPrecision(15)))) / f;
  return Object.is(x, -0) ? 0 : x;
}

export interface EvalContext {
  rowId: string;
  columnId: string;
  ref(rowId: string, columnName: string): Scalar | FErr;
  colIdByName(name: string): string | null;
  children(rowId: string): string[];
  parent(rowId: string): string | null;
  valueById(rowId: string, columnId: string): Scalar | FErr;
  today: string;
}

const FUNCTIONS = new Set([
  'IF', 'IFERROR', 'AND', 'OR', 'NOT', 'ISBLANK', 'ISERROR', 'ROUND', 'ABS', 'INT',
  'SUM', 'AVG', 'AVERAGE', 'MIN', 'MAX', 'COUNT', 'CHILDREN', 'PARENT', 'CALCPERCENT',
  'NETDAYS', 'TODAY', 'DATE', 'LEN', 'UPPER', 'LOWER', 'HASCHILDREN',
]);
export const SUPPORTED_FUNCTIONS = [...FUNCTIONS].sort();

function evaluate(node: Node, ctx: EvalContext): Val {
  switch (node.k) {
    case 'num':
      return node.v;
    case 'str':
      return node.v;
    case 'bool':
      return node.v;
    case 'ref':
      return ctx.ref(ctx.rowId, node.name);
    case 'unary': {
      const v = scalar(evaluate(node.e, ctx));
      if (isErr(v)) return v;
      const n = toNumber(v);
      if (isErr(n)) return n;
      return node.op === '-' ? -n : n;
    }
    case 'bin':
      return binary(node.op, scalar(evaluate(node.l, ctx)), scalar(evaluate(node.r, ctx)));
    case 'call':
      return call(node.name, node.args, ctx);
  }
}

/** A range in a scalar position is an error (e.g. =CHILDREN()+1). */
function scalar(v: Val): Scalar | FErr {
  return isRange(v) ? new FErr('#ERROR') : v;
}

function binary(op: string, a: Scalar | FErr, b: Scalar | FErr): Val {
  if (isErr(a)) return a;
  if (isErr(b)) return b;
  const blankVsDate = (x: Scalar, y: Scalar) => (isBlank(x) && isDate(y)) || (isBlank(y) && isDate(x));
  switch (op) {
    case '&':
      return toText(a) + toText(b);
    case '=':
      return compare(a, b) === 0;
    case '<>':
      return compare(a, b) !== 0;
    case '<':
      if (blankVsDate(a, b)) return false;
      return compare(a, b) < 0;
    case '>':
      if (blankVsDate(a, b)) return false;
      return compare(a, b) > 0;
    case '<=':
      if (blankVsDate(a, b)) return false;
      return compare(a, b) <= 0;
    case '>=':
      if (blankVsDate(a, b)) return false;
      return compare(a, b) >= 0;
  }
  // A blank date compared or subtracted is blank/false, not 0 or "" (Smartsheet).
  if (op === '-' && blankVsDate(a, b)) return null;
  // Smartsheet: "+" joins text when either side is non-numeric text; blank +/- blank stays blank.
  if (op === '+' || op === '-') {
    if (isBlank(a) && isBlank(b)) return null;
    if (op === '+') {
      const isText = (v: Scalar) => typeof v === 'string' && v.trim() !== '' && !numericLike(v) && !isDate(v);
      if (isText(a) || isText(b)) return toText(a) + toText(b);
    }
  }
  // Date arithmetic: date - date = days; date +/- n = date.
  if (op === '-' && isDate(a) && isDate(b)) return dateToDays(a) - dateToDays(b);
  if ((op === '+' || op === '-') && isDate(a) && !isDate(b)) {
    const n = toNumber(b);
    if (isErr(n)) return n;
    return daysToDate(dateToDays(a) + (op === '+' ? n : -n));
  }
  if (op === '+' && isDate(b) && !isDate(a)) {
    const n = toNumber(a);
    if (isErr(n)) return n;
    return daysToDate(dateToDays(b) + n);
  }
  const x = toNumber(a);
  const y = toNumber(b);
  if (isErr(x)) return x;
  if (isErr(y)) return y;
  switch (op) {
    case '+':
      return x + y;
    case '-':
      return x - y;
    case '*':
      return x * y;
    case '/':
      return y === 0 ? new FErr('#DIV/0') : x / y;
    case '^':
      return Math.pow(x, y);
  }
  return new FErr('#ERROR');
}

function call(name: string, argNodes: Node[], ctx: EvalContext): Val {
  if (!FUNCTIONS.has(name)) return new FErr('#NAME?');
  const arity = (min: number, max: number) => argNodes.length >= min && argNodes.length <= max;

  // Lazily evaluated / hierarchy functions first.
  switch (name) {
    case 'IF': {
      if (!arity(2, 3)) return new FErr('#ERROR');
      const c = scalar(evaluate(argNodes[0], ctx));
      if (isErr(c)) return c;
      if (toBool(c)) return evaluate(argNodes[1], ctx);
      return argNodes[2] ? evaluate(argNodes[2], ctx) : null;
    }
    case 'IFERROR': {
      if (!arity(2, 2)) return new FErr('#ERROR');
      const v = evaluate(argNodes[0], ctx);
      return isErr(v) ? evaluate(argNodes[1], ctx) : v;
    }
    case 'ISERROR': {
      if (!arity(1, 1)) return new FErr('#ERROR');
      return isErr(evaluate(argNodes[0], ctx));
    }
    case 'CHILDREN':
    case 'PARENT': {
      if (!arity(0, 1)) return new FErr('#ERROR');
      let colId = ctx.columnId;
      if (argNodes.length === 1) {
        const a = argNodes[0];
        if (a.k !== 'ref') return new FErr('#ERROR');
        const id = ctx.colIdByName(a.name);
        if (!id) return new FErr('#REF');
        colId = id;
      }
      if (name === 'CHILDREN') {
        return { range: ctx.children(ctx.rowId).map((cid) => ctx.valueById(cid, colId)) };
      }
      const pid = ctx.parent(ctx.rowId);
      return pid ? ctx.valueById(pid, colId) : null;
    }
    case 'HASCHILDREN':
      return ctx.children(ctx.rowId).length > 0;
    case 'TODAY': {
      if (argNodes.length === 0) return ctx.today;
      if (argNodes.length > 1) return new FErr('#ERROR');
      // TODAY(n) is n days from today.
      const n = toNumber(scalar(evaluate(argNodes[0], ctx)) as Scalar);
      return isErr(n) ? n : daysToDate(dateToDays(ctx.today) + n);
    }
  }

  const raw = argNodes.map((n) => evaluate(n, ctx));

  switch (name) {
    case 'SUM': {
      const v = flatten(raw);
      if (isErr(v)) return v;
      return numbersOf(v).reduce((s, n) => s + n, 0);
    }
    case 'AVG':
    case 'AVERAGE': {
      const v = flatten(raw);
      if (isErr(v)) return v;
      const nums = numbersOf(v);
      return nums.length ? nums.reduce((s, n) => s + n, 0) / nums.length : new FErr('#DIV/0');
    }
    case 'MIN':
    case 'MAX': {
      const v = flatten(raw);
      if (isErr(v)) return v;
      const present = v.filter((x) => !isBlank(x));
      if (present.length === 0) return null;
      if (present.every(isDate)) {
        const sorted = [...(present as string[])].sort();
        return name === 'MIN' ? sorted[0] : sorted[sorted.length - 1];
      }
      const nums = numbersOf(present);
      if (nums.length === 0) return null;
      return name === 'MIN' ? Math.min(...nums) : Math.max(...nums);
    }
    case 'COUNT': {
      const v = flatten(raw);
      if (isErr(v)) return v;
      return v.filter((x) => !isBlank(x) && x !== false).length;
    }
    case 'CALCPERCENT': {
      // Weighted completion: sum(pct_i * w_i) / sum(w_i). Without weights (or all-zero weights) → simple average.
      if (!arity(1, 2)) return new FErr('#ERROR');
      const pctsV = raw[0];
      const pcts = isRange(pctsV) ? pctsV.range : [scalar(pctsV)];
      const wV = raw[1];
      const weights = wV === undefined ? null : isRange(wV) ? wV.range : [scalar(wV)];
      if (pcts.length === 0) return null;
      let num = 0;
      let den = 0;
      let simple = 0;
      for (let i = 0; i < pcts.length; i++) {
        const p = pcts[i];
        if (isErr(p)) return p;
        const pn = toNumber(p);
        if (isErr(pn)) return pn;
        simple += pn;
        let w = 1;
        if (weights) {
          const wi = weights[i] ?? null;
          if (isErr(wi)) return wi;
          const wn = toNumber(wi);
          if (isErr(wn)) return wn;
          w = Math.max(0, wn);
        }
        num += pn * w;
        den += w;
      }
      return den > 0 ? num / den : simple / pcts.length;
    }
  }

  // Scalar functions
  const args: Scalar[] = [];
  for (const a of raw) {
    const s = scalar(a);
    if (isErr(s)) {
      if (name === 'ISBLANK') return false;
      return s;
    }
    args.push(s);
  }
  switch (name) {
    case 'AND':
      return args.length ? args.every(toBool) : new FErr('#ERROR');
    case 'OR':
      return args.length ? args.some(toBool) : new FErr('#ERROR');
    case 'NOT':
      return args.length === 1 ? !toBool(args[0]) : new FErr('#ERROR');
    case 'ISBLANK':
      return args.length === 1 ? isBlank(args[0]) : new FErr('#ERROR');
    case 'ROUND': {
      if (!arity(1, 2)) return new FErr('#ERROR');
      const n = toNumber(args[0]);
      if (isErr(n)) return n;
      const d = args.length > 1 ? toNumber(args[1]) : 0;
      if (isErr(d)) return d;
      return roundTo(n, Math.trunc(d));
    }
    case 'ABS':
    case 'INT': {
      if (args.length !== 1) return new FErr('#ERROR');
      const n = toNumber(args[0]);
      if (isErr(n)) return n;
      return name === 'ABS' ? Math.abs(n) : Math.floor(n);
    }
    case 'NETDAYS': {
      // Calendar days between two dates, inclusive (Smartsheet NETDAYS semantics).
      if (args.length !== 2) return new FErr('#ERROR');
      const [s, e] = args;
      if (isBlank(s) || isBlank(e)) return null;
      if (!isDate(s) || !isDate(e)) return new FErr('#VALUE');
      const d = dateToDays(e) - dateToDays(s);
      return d >= 0 ? d + 1 : d - 1;
    }
    case 'DATE': {
      if (args.length !== 3) return new FErr('#ERROR');
      const nums = args.map(toNumber);
      for (const n of nums) if (isErr(n)) return n;
      const [y, m, d] = nums as number[];
      return new Date(Date.UTC(y, m - 1, d)).toISOString().slice(0, 10);
    }
    case 'LEN':
      return args.length === 1 ? toText(args[0]).length : new FErr('#ERROR');
    case 'UPPER':
      return args.length === 1 ? toText(args[0]).toUpperCase() : new FErr('#ERROR');
    case 'LOWER':
      return args.length === 1 ? toText(args[0]).toLowerCase() : new FErr('#ERROR');
  }
  return new FErr('#NAME?');
}

function finalize(v: Val): CellValue {
  if (isErr(v)) return v.code;
  if (isRange(v)) return '#ERROR';
  if (typeof v === 'number') {
    if (Number.isNaN(v)) return '#ERROR';
    if (!Number.isFinite(v)) return '#DIV/0';
    // Trim binary floating-point noise (0.1 + 0.2 → 0.3).
    return parseFloat(v.toPrecision(12));
  }
  // Smartsheet trims leading/trailing whitespace on text results.
  if (typeof v === 'string') return v.trim();
  return v;
}

/** Returns the formula that applies to a cell, if any. */
export function formulaFor(column: EngineColumn, raw: CellRaw | undefined): string | null {
  if (column.type === 'formula') return column.formula ?? null;
  if (typeof raw === 'string' && raw.startsWith('=') && raw.length > 1) return raw;
  return null;
}

/** Validate a formula. Returns an error message or null. */
export function validateFormula(formula: string, columnNames: string[]): string | null {
  let node: Node;
  try {
    node = parseFormula(formula);
  } catch (e) {
    return e instanceof FormulaSyntaxError ? e.message : 'Unparseable formula';
  }
  const known = new Set(columnNames.map((n) => n.toLowerCase()));
  let problem: string | null = null;
  const walk = (n: Node) => {
    if (problem) return;
    if (n.k === 'ref' && !known.has(n.name.toLowerCase())) problem = `Unknown column [${n.name}]`;
    else if (n.k === 'call') {
      if (!FUNCTIONS.has(n.name)) problem = `Unknown function ${n.name}()`;
      n.args.forEach(walk);
    } else if (n.k === 'unary') walk(n.e);
    else if (n.k === 'bin') {
      walk(n.l);
      walk(n.r);
    }
  };
  walk(node);
  return problem;
}

/**
 * Evaluate every formula cell in a sheet.
 * Returns display values for every row/column (non-formula cells pass through).
 * Evaluation is lazy + memoized per cell, so dependency order across rows (CHILDREN/PARENT)
 * is resolved automatically; cycles yield "#CIRCULAR" instead of recursing forever.
 */
export function computeSheet(
  columns: EngineColumn[],
  rows: EngineRow[],
  options: ComputeOptions = {},
): Map<string, Record<string, CellValue>> {
  const today = options.today ?? new Date().toISOString().slice(0, 10);
  const colById = new Map(columns.map((c) => [c.id, c]));
  const colByName = new Map(columns.map((c) => [c.name.trim().toLowerCase(), c]));
  const rowById = new Map(rows.map((r) => [r.id, r]));
  const childrenOf = new Map<string, string[]>();
  for (const r of rows) {
    if (r.parentId && rowById.has(r.parentId)) {
      const list = childrenOf.get(r.parentId) ?? [];
      list.push(r.id);
      childrenOf.set(r.parentId, list);
    }
  }
  const parsed = new Map<string, Node | FErr>();
  const memo = new Map<string, Scalar | FErr>();
  const visiting = new Set<string>();

  const parse = (f: string): Node | FErr => {
    let n = parsed.get(f);
    if (!n) {
      try {
        n = parseFormula(f);
      } catch {
        n = new FErr('#UNPARSEABLE');
      }
      parsed.set(f, n);
    }
    return n;
  };

  const valueById = (rowId: string, columnId: string): Scalar | FErr => {
    const row = rowById.get(rowId);
    const col = colById.get(columnId);
    if (!row || !col) return new FErr('#REF');
    const raw = row.cells[columnId];
    const formula = formulaFor(col, raw);
    if (formula === null) {
      if (raw === undefined || raw === '') return null;
      return raw as Scalar;
    }
    const key = rowId + '\u0000' + columnId;
    const cached = memo.get(key);
    if (cached !== undefined) return cached;
    if (visiting.has(key)) return new FErr('#CIRCULAR');
    visiting.add(key);
    let result: Scalar | FErr;
    try {
      const node = parse(formula);
      if (isErr(node)) result = node;
      else {
        const v = evaluate(node, ctxFor(rowId, columnId));
        result = isRange(v) ? new FErr('#ERROR') : v;
      }
    } catch {
      result = new FErr('#ERROR');
    } finally {
      visiting.delete(key);
    }
    memo.set(key, result);
    return result;
  };

  const ctxFor = (rowId: string, columnId: string): EvalContext => ({
    rowId,
    columnId,
    today,
    ref: (rid, name) => {
      const col = colByName.get(name.trim().toLowerCase());
      return col ? valueById(rid, col.id) : new FErr('#REF');
    },
    colIdByName: (name) => colByName.get(name.trim().toLowerCase())?.id ?? null,
    children: (rid) => childrenOf.get(rid) ?? [],
    parent: (rid) => {
      const p = rowById.get(rid)?.parentId ?? null;
      return p && rowById.has(p) ? p : null;
    },
    valueById,
  });

  const out = new Map<string, Record<string, CellValue>>();
  for (const r of rows) {
    const vals: Record<string, CellValue> = {};
    for (const c of columns) {
      const v = valueById(r.id, c.id);
      vals[c.id] = finalize(v);
    }
    out.set(r.id, vals);
  }
  return out;
}

/** Convenience: evaluate a single formula against one row's named values (no hierarchy). */
export function evaluateFormula(formula: string, values: Record<string, CellRaw> = {}, options: ComputeOptions = {}): CellValue {
  const columns: EngineColumn[] = Object.keys(values).map((name, i) => ({ id: `c${i}`, name, type: 'text' }));
  columns.push({ id: '__f', name: '__formula__', type: 'formula', formula });
  const cells: Record<string, CellRaw> = {};
  Object.values(values).forEach((v, i) => (cells[`c${i}`] = v));
  return computeSheet(columns, [{ id: 'r', parentId: null, cells }], options).get('r')!['__f'];
}
