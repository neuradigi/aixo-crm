import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { toObservable, toSignal } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';
import { catchError, map, of, switchMap } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';
import { conditionFieldsFor } from './condition-fields';

/** One case: the exit it opens (`label`) and the value that picks it. */
interface SwitchCase {
  label: string;
  value: string | number | boolean;
}

const DEFAULT_EXIT = 'default';
const MAX_LABEL = 64;

function isCase(entry: unknown): entry is SwitchCase {
  return (
    typeof entry === 'object' && entry !== null && typeof (entry as SwitchCase).label === 'string'
  );
}

/**
 * `branch.switch` editor — pick a field of the trigger event, then one
 * case per value; each case is an exit on the canvas (named by its value)
 * and `default` takes the rest. Saves the engine's `BranchSwitchConfig`:
 * `{path, branches: [{label, value}]}`.
 *
 * Renaming or removing a case moves / drops its connected edge in the
 * same undo step, so it writes through `CanvasStateService` directly
 * rather than the editors' `configChange`.
 */
@Component({
  selector: 'app-switch-editor',
  standalone: true,
  imports: [LucideAngularModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './switch-editor.component.html',
})
export class SwitchEditorComponent {
  private readonly state = inject(CanvasStateService);

  readonly node = input.required<CanvasNode>();
  readonly validityChange = output<boolean>();

  readonly eventType = computed(() => this.state.triggerEventType());
  private readonly conditionSource = conditionFieldsFor(
    inject(WorkflowsApiService),
    this.eventType,
  );

  readonly path = computed<string>(() => (this.node().config?.['path'] as string) ?? '');
  readonly cases = computed<SwitchCase[]>(() => {
    const branches = this.node().config?.['branches'];
    return Array.isArray(branches) ? branches.filter(isCase) : [];
  });

  readonly field = computed(() =>
    this.conditionSource.fields().find((candidate) => candidate.path === this.path()),
  );
  readonly fieldOptions = computed<MobileSelectOption[]>(() =>
    this.conditionSource.fields().map((f) => ({
      value: f.path,
      label: f.label,
      group: f.group,
      description: f.help_text ?? undefined,
    })),
  );
  readonly pathKnown = computed(() => this.path() === '' || this.field() !== undefined);
  readonly isEnum = computed(() => this.field()?.type === 'enum');
  readonly isNumber = computed(() => ['number', 'currency'].includes(this.field()?.type ?? ''));

  /** Values of a list field (lead sources, stages, …); `null` while loading. */
  readonly valueOptions = toSignal(
    toObservable(computed(() => (this.isEnum() ? this.path() : ''))).pipe(
      switchMap((path) =>
        path
          ? this.conditionSource.loadOptions(path).pipe(
              map((options) => options.map((o) => ({ value: o.value, label: o.label }))),
              catchError(() => of([] as MobileSelectOption[])),
            )
          : of(null),
      ),
    ),
    { initialValue: null },
  );

  readonly problem = computed<string | null>(() => {
    const labels = this.cases().map((c) => c.label);
    if (!this.path()) return 'Pick the field to switch on.';
    if (labels.length === 0) return 'Add at least one case.';
    if (labels.includes(DEFAULT_EXIT)) return 'A case can’t be called “default”.';
    if (new Set(labels).size !== labels.length) return 'Two cases have the same value.';
    if (labels.some((label) => label.length > MAX_LABEL)) {
      return `A case value can be at most ${MAX_LABEL} characters.`;
    }
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  /** Values not used by another case — `current` stays pickable. */
  optionsFor(current: string): MobileSelectOption[] {
    const used = new Set(this.cases().map((c) => c.label));
    return (this.valueOptions() ?? []).filter((o) => o.value === current || !used.has(o.value));
  }

  /** Cases mean nothing for another field: switching clears them (and
   *  their edges) — one undo step brings them back. */
  setPath(path: string): void {
    if (path === this.path()) return;
    const dropped = new Map<string, string | null>(this.cases().map((c) => [c.label, null]));
    this.write({ path, branches: [] }, dropped);
  }

  addCase(raw: string): void {
    const label = raw.trim();
    if (!label) return;
    this.write({ branches: [...this.cases(), { label, value: this.typed(label) }] });
  }

  setCaseValue(index: number, raw: string): void {
    const label = raw.trim();
    const current = this.cases()[index];
    if (!current || label === current.label) return;
    if (!label) {
      this.removeCase(index);
      return;
    }
    const branches = this.cases().map((c, i) =>
      i === index ? { label, value: this.typed(label) } : c,
    );
    this.write({ branches }, new Map([[current.label, label]]));
  }

  removeCase(index: number): void {
    const current = this.cases()[index];
    if (!current) return;
    this.write(
      { branches: this.cases().filter((_, i) => i !== index) },
      new Map([[current.label, null]]),
    );
  }

  private typed(label: string): string | number {
    return this.isNumber() && !Number.isNaN(Number(label)) ? Number(label) : label;
  }

  private write(
    patch: Record<string, unknown>,
    exitRenames: ReadonlyMap<string, string | null> = new Map(),
  ): void {
    this.state.updateNodeConfig(this.node().id, patch, exitRenames);
  }
}
