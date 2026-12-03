import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';
import { Observable } from 'rxjs';

import { MobileSelectComponent, MobileSelectOption } from '../forms/mobile-select.component';
import {
  BuilderOp,
  ConditionAst,
  ConditionField,
  ConditionFieldOption,
  ConditionFieldType,
  ConditionRule,
  Conjunction,
  OPS_BY_TYPE,
  fieldType,
  fromAst,
  hasValueList,
  isListOp,
  needsValue,
  opLabel,
  toAst,
} from './condition-ast';

/**
 * Shared condition builder — rules joined by AND / OR, saved as the
 * engine's condition AST (`condition-ast.ts`). The host passes the fields
 * that can be tested and, for list fields, a loader for their values;
 * the builder never calls an API itself.
 *
 * A saved condition it can't show as rules (nested groups, other ops) is
 * kept exactly as it is until the user clears it.
 */
@Component({
  selector: 'crm-condition-builder',
  standalone: true,
  imports: [FormsModule, LucideAngularModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './condition-builder.component.html',
})
export class ConditionBuilderComponent {
  private readonly destroyRef = inject(DestroyRef);

  readonly conditions = input<ConditionAst | null>(null);
  readonly fields = input<ReadonlyArray<ConditionField>>([]);
  readonly loadOptions = input<
    ((path: string) => Observable<ReadonlyArray<ConditionFieldOption>>) | null
  >(null);
  readonly disabled = input(false);
  readonly conditionsChange = output<ConditionAst | null>();

  readonly rules = signal<ConditionRule[]>([]);
  readonly conjunction = signal<Conjunction>('all');
  /** The saved condition can't be shown as rules — it's left as is. */
  readonly unreadable = signal(false);

  private readonly options = signal<ReadonlyMap<string, ReadonlyArray<MobileSelectOption>>>(
    new Map(),
  );
  private readonly requested = new Set<string>();
  /** The last condition this builder emitted, so the echo coming back
   *  through `conditions` doesn't rebuild the rules being edited. */
  private lastEmitted = 'null';

  readonly fieldOptions = computed<MobileSelectOption[]>(() =>
    this.fields().map((f) => ({
      value: f.path,
      label: f.label,
      group: f.group,
      description: f.help_text ?? undefined,
    })),
  );

  private readonly fieldsByPath = computed(
    () => new Map(this.fields().map((field) => [field.path, field])),
  );

  constructor() {
    effect(() => {
      const key = JSON.stringify(this.conditions() ?? null);
      untracked(() => {
        if (key === this.lastEmitted) return;
        this.lastEmitted = key;
        const parsed = fromAst(this.conditions());
        this.unreadable.set(parsed === null);
        this.conjunction.set(parsed?.conjunction ?? 'all');
        this.rules.set(parsed?.rules ?? []);
        this.loadRuleOptions();
      });
    });
    // Fields can arrive after the condition; list values follow them.
    effect(() => {
      this.fields();
      untracked(() => this.loadRuleOptions());
    });
  }

  // --- reading ----------------------------------------------------------

  isKnown(path: string): boolean {
    return path === '' || this.fieldsByPath().has(path);
  }

  typeOf(path: string): ConditionFieldType {
    return fieldType(this.fieldsByPath().get(path));
  }

  opOptions(rule: ConditionRule): MobileSelectOption[] {
    const type = this.typeOf(rule.path);
    const ops = OPS_BY_TYPE[type].includes(rule.op)
      ? OPS_BY_TYPE[type]
      : [rule.op, ...OPS_BY_TYPE[type]];
    return ops.map((op) => ({ value: op, label: opLabel(op, type) }));
  }

  hasValueList(path: string): boolean {
    return hasValueList(this.typeOf(path));
  }

  needsValue(rule: ConditionRule): boolean {
    return needsValue(rule.op);
  }

  isList(rule: ConditionRule): boolean {
    return isListOp(rule.op);
  }

  valueOptions(path: string): ReadonlyArray<MobileSelectOption> | null {
    return this.options().get(path) ?? null;
  }

  /** List values not picked yet, for the "add a value" picker. */
  remainingOptions(rule: ConditionRule): MobileSelectOption[] {
    const picked = new Set(rule.value as string[]);
    return (this.valueOptions(rule.path) ?? []).filter((option) => !picked.has(option.value));
  }

  valueLabel(path: string, value: string): string {
    return this.valueOptions(path)?.find((option) => option.value === value)?.label ?? value;
  }

  listValues(rule: ConditionRule): string[] {
    return Array.isArray(rule.value) ? rule.value : [];
  }

  textValue(rule: ConditionRule): string {
    return Array.isArray(rule.value) ? rule.value.join(', ') : rule.value;
  }

  // --- editing ----------------------------------------------------------

  addRule(): void {
    this.rules.update((rules) => [...rules, { path: '', op: 'eq', value: '' }]);
  }

  removeRule(index: number): void {
    this.rules.update((rules) => rules.filter((_, i) => i !== index));
    this.emit();
  }

  setField(index: number, path: string): void {
    const op = OPS_BY_TYPE[this.typeOf(path)][0];
    this.patch(index, { path, op, value: isListOp(op) ? [] : '' });
    this.loadRuleOptions();
  }

  setOp(index: number, op: string): void {
    const next = op as BuilderOp;
    const rule = this.rules()[index];
    let value = rule.value;
    if (isListOp(next) && !Array.isArray(value)) value = value ? [value] : [];
    if (!isListOp(next) && Array.isArray(value)) value = value[0] ?? '';
    if (!needsValue(next)) value = '';
    this.patch(index, { op: next, value });
  }

  setValue(index: number, value: string): void {
    this.patch(index, { value });
  }

  /** Free-text list ("is any of" on a text field): comma-separated. */
  setTextList(index: number, text: string): void {
    const value = text
      .split(',')
      .map((item) => item.trim())
      .filter((item) => item !== '');
    this.patch(index, { value });
  }

  addListValue(index: number, value: string): void {
    const current = this.listValues(this.rules()[index]);
    if (value && !current.includes(value)) this.patch(index, { value: [...current, value] });
  }

  removeListValue(index: number, value: string): void {
    const current = this.listValues(this.rules()[index]);
    this.patch(index, { value: current.filter((item) => item !== value) });
  }

  toggleConjunction(): void {
    this.conjunction.update((value) => (value === 'all' ? 'any' : 'all'));
    this.emit();
  }

  clearUnreadable(): void {
    this.unreadable.set(false);
    this.rules.set([]);
    this.emit();
  }

  private patch(index: number, change: Partial<ConditionRule>): void {
    this.rules.update((rules) =>
      rules.map((rule, i) => (i === index ? { ...rule, ...change } : rule)),
    );
    this.emit();
  }

  private emit(): void {
    const ast = toAst(this.conjunction(), this.rules(), (path) => this.typeOf(path));
    this.lastEmitted = JSON.stringify(ast);
    this.conditionsChange.emit(ast);
  }

  private loadRuleOptions(): void {
    const loader = this.loadOptions();
    if (!loader) return;
    for (const rule of this.rules()) {
      const path = rule.path;
      if (!hasValueList(this.typeOf(path)) || this.requested.has(path)) continue;
      this.requested.add(path);
      loader(path)
        .pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe({
          next: (options) => this.setOptions(path, options),
          error: () => this.setOptions(path, []),
        });
    }
  }

  private setOptions(path: string, options: ReadonlyArray<ConditionFieldOption>): void {
    this.options.update((map) =>
      new Map(map).set(
        path,
        options.map((option) => ({ value: option.value, label: option.label })),
      ),
    );
  }
}
