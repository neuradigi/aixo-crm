/**
 * The engine's condition AST (`API/src/app/core/events/conditions.py`) and
 * the flat rule list the shared condition builder edits.
 *
 * The builder edits one level: rules joined by AND (`all`) or OR (`any`).
 * "Is empty" is saved as the engine's `is_null`, "is not empty" as
 * `not is_null` — or `is_empty` / `not is_empty` on a tags field, where an
 * empty list counts as empty. Anything else (nested groups, other ops)
 * can't be shown as rules — `fromAst` returns `null` and the builder keeps
 * it untouched.
 */

/** A condition as the engine stores and evaluates it. */
export type ConditionAst =
  | { path: string; op: string; value?: unknown }
  | { all: ConditionAst[] }
  | { any: ConditionAst[] }
  | { not: ConditionAst };

export type ConditionFieldType =
  | 'text'
  | 'number'
  | 'currency'
  | 'date'
  | 'datetime'
  | 'boolean'
  | 'enum'
  | 'tags';

/** A field a condition can test; `path` is relative to what the
 *  condition is evaluated against (the event payload). */
export interface ConditionField {
  path: string;
  label: string;
  type: string;
  group: string;
  help_text?: string | null;
}

export interface ConditionFieldOption {
  value: string;
  label: string;
}

export type BuilderOp =
  | 'eq'
  | 'neq'
  | 'contains'
  | 'starts_with'
  | 'ends_with'
  | 'in'
  | 'not_in'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'overlaps'
  | 'is_empty'
  | 'is_not_empty';

export type Conjunction = 'all' | 'any';

/** One rule. `value` is a list for "is any of" / "is none of". */
export interface ConditionRule {
  path: string;
  op: BuilderOp;
  value: string | string[];
}

const ENGINE_OPS: ReadonlySet<string> = new Set([
  'eq',
  'neq',
  'contains',
  'starts_with',
  'ends_with',
  'in',
  'not_in',
  'gt',
  'gte',
  'lt',
  'lte',
  'overlaps',
]);

export const OPS_BY_TYPE: Record<ConditionFieldType, readonly BuilderOp[]> = {
  text: [
    'eq',
    'neq',
    'contains',
    'starts_with',
    'ends_with',
    'in',
    'not_in',
    'is_empty',
    'is_not_empty',
  ],
  enum: ['eq', 'neq', 'in', 'not_in', 'is_empty', 'is_not_empty'],
  number: ['eq', 'neq', 'gt', 'gte', 'lt', 'lte', 'is_empty', 'is_not_empty'],
  currency: ['eq', 'neq', 'gt', 'gte', 'lt', 'lte', 'is_empty', 'is_not_empty'],
  date: ['eq', 'gt', 'lt', 'is_empty', 'is_not_empty'],
  datetime: ['gt', 'lt', 'is_empty', 'is_not_empty'],
  boolean: ['eq'],
  tags: ['overlaps', 'is_empty', 'is_not_empty'],
};

const OP_LABELS: Record<BuilderOp, string> = {
  eq: 'is',
  neq: 'is not',
  contains: 'contains',
  starts_with: 'starts with',
  ends_with: 'ends with',
  in: 'is any of',
  not_in: 'is none of',
  gt: 'is more than',
  gte: 'is at least',
  lt: 'is less than',
  lte: 'is at most',
  overlaps: 'has any of',
  is_empty: 'is empty',
  is_not_empty: 'is not empty',
};

export function opLabel(op: BuilderOp, type: ConditionFieldType): string {
  if (type === 'date' || type === 'datetime') {
    if (op === 'gt') return 'is after';
    if (op === 'lt') return 'is before';
  }
  return OP_LABELS[op];
}

export function fieldType(field: ConditionField | undefined): ConditionFieldType {
  const type = field?.type;
  return type && type in OPS_BY_TYPE ? (type as ConditionFieldType) : 'text';
}

export function isListOp(op: BuilderOp): boolean {
  return op === 'in' || op === 'not_in' || op === 'overlaps';
}

/** Field types whose values are picked from a loaded list. */
export function hasValueList(type: ConditionFieldType): boolean {
  return type === 'enum' || type === 'tags';
}

function isEmptyOp(op: unknown): boolean {
  return op === 'is_null' || op === 'is_empty';
}

export function needsValue(op: BuilderOp): boolean {
  return op !== 'is_empty' && op !== 'is_not_empty';
}

function isRecord(node: unknown): node is Record<string, unknown> {
  return typeof node === 'object' && node !== null && !Array.isArray(node);
}

function ruleFrom(node: unknown): ConditionRule | null {
  if (!isRecord(node)) return null;
  if ('not' in node) {
    const inner = node['not'];
    if (isRecord(inner) && isEmptyOp(inner['op']) && typeof inner['path'] === 'string') {
      return { path: inner['path'], op: 'is_not_empty', value: '' };
    }
    return null;
  }
  const { path, op, value } = node;
  if (typeof path !== 'string' || typeof op !== 'string') return null;
  if (isEmptyOp(op)) return { path, op: 'is_empty', value: '' };
  if (!ENGINE_OPS.has(op)) return null;
  if (op === 'in' || op === 'not_in' || op === 'overlaps') {
    return { path, op, value: Array.isArray(value) ? value.map(String) : [] };
  }
  return {
    path,
    op: op as BuilderOp,
    value: value === null || value === undefined ? '' : String(value),
  };
}

/** Rules for a saved condition — `null` when it can't be shown as one
 *  level of rules (it is then left as it is). */
export function fromAst(ast: unknown): { conjunction: Conjunction; rules: ConditionRule[] } | null {
  if (ast === null || ast === undefined || (isRecord(ast) && Object.keys(ast).length === 0)) {
    return { conjunction: 'all', rules: [] };
  }
  if (!isRecord(ast)) return null;
  const conjunction: Conjunction | null = 'all' in ast ? 'all' : 'any' in ast ? 'any' : null;
  const nodes = conjunction ? ast[conjunction] : [ast];
  if (!Array.isArray(nodes)) return null;
  const rules: ConditionRule[] = [];
  for (const node of nodes) {
    const rule = ruleFrom(node);
    if (rule === null) return null;
    rules.push(rule);
  }
  return { conjunction: conjunction ?? 'all', rules };
}

function typedValue(raw: string, type: ConditionFieldType): unknown {
  if (
    (type === 'number' || type === 'currency') &&
    raw.trim() !== '' &&
    !Number.isNaN(Number(raw))
  ) {
    return Number(raw);
  }
  if (type === 'boolean') return raw === 'true';
  return raw;
}

/** The engine condition for `rules`; `null` when no rule has a field. */
export function toAst(
  conjunction: Conjunction,
  rules: readonly ConditionRule[],
  typeOf: (path: string) => ConditionFieldType,
): ConditionAst | null {
  const nodes: ConditionAst[] = rules
    .filter((rule) => rule.path !== '')
    .map((rule) => {
      const type = typeOf(rule.path);
      const emptyOp = type === 'tags' ? 'is_empty' : 'is_null';
      if (rule.op === 'is_empty') return { path: rule.path, op: emptyOp };
      if (rule.op === 'is_not_empty') return { not: { path: rule.path, op: emptyOp } };
      const value = Array.isArray(rule.value)
        ? rule.value.map((item) => typedValue(item, type))
        : typedValue(rule.value, type);
      return { path: rule.path, op: rule.op, value };
    });
  if (nodes.length === 0) return null;
  return conjunction === 'all' ? { all: nodes } : { any: nodes };
}
