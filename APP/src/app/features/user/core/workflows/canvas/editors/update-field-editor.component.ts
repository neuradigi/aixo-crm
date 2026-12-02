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
import { FormsModule } from '@angular/forms';
import { catchError, of, startWith, switchMap } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { RecordField, WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode } from '../canvas-state.service';

type Entity = 'contact' | 'lead';
type InputKind = 'text' | 'number' | 'date' | 'datetime' | 'boolean' | 'select' | 'multiselect';

/** Which input each field type gets. Text types may hold `{{variables}}`
 *  (the engine's `TEXT_FIELD_TYPES`). */
const INPUT_KINDS: Readonly<Record<string, InputKind>> = {
  text: 'text',
  email: 'text',
  phone: 'text',
  number: 'number',
  currency: 'number',
  date: 'date',
  datetime: 'datetime',
  boolean: 'boolean',
  select: 'select',
  multiselect: 'multiselect',
};

const BOOLEAN_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'true', label: 'Yes' },
  { value: 'false', label: 'No' },
];

/**
 * `record.update_contact_field` / `record.update_lead_field` — the
 * engine's `UpdateContactFieldConfig` / `UpdateLeadFieldConfig`: pick one
 * of the record's fields (`GET /workflows/record-fields` — its own fields,
 * then its custom fields), then a value in an input that fits the field's
 * type. An empty value is left out of the config, so a half-built step
 * still saves as a draft.
 */
@Component({
  selector: 'app-update-field-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './update-field-editor.component.html',
})
export class UpdateFieldEditorComponent {
  private readonly api = inject(WorkflowsApiService);

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly booleanOptions = BOOLEAN_OPTIONS;

  readonly entity = computed<Entity>(() =>
    this.node().type === 'record.update_lead_field' ? 'lead' : 'contact',
  );

  /** The record's fields; `null` while loading. */
  private readonly fields = toSignal(
    toObservable(this.entity).pipe(
      switchMap((entity) =>
        this.api.listRecordFields(entity).pipe(
          catchError(() => of<RecordField[]>([])),
          startWith(null),
        ),
      ),
    ),
    { initialValue: null },
  );

  readonly fieldOptions = computed<MobileSelectOption[] | null>(() => {
    const own = this.entity() === 'lead' ? 'Lead fields' : 'Contact fields';
    return (
      this.fields()?.map((f) => ({
        value: f.path,
        label: f.label,
        group: f.custom ? 'Custom fields' : own,
      })) ?? null
    );
  });

  readonly fieldPath = computed<string>(
    () => (this.node().config?.['field_path'] as string | undefined) ?? '',
  );
  readonly field = computed<RecordField | null>(
    () => this.fields()?.find((f) => f.path === this.fieldPath()) ?? null,
  );
  readonly kind = computed<InputKind>(() => INPUT_KINDS[this.field()?.type ?? 'text'] ?? 'text');

  private readonly value = computed<unknown>(() => this.node().config?.['value']);
  readonly textValue = computed<string>(() => {
    const value = this.value();
    return typeof value === 'string' ? value : '';
  });
  readonly numberValue = computed<number | null>(() => {
    const value = this.value();
    return typeof value === 'number' ? value : null;
  });
  readonly booleanValue = computed<string>(() => {
    const value = this.value();
    return typeof value === 'boolean' ? String(value) : '';
  });
  readonly multiValue = computed<string[]>(() => {
    const value = this.value();
    return Array.isArray(value) ? (value as string[]) : [];
  });
  readonly choiceOptions = computed<MobileSelectOption[]>(() =>
    (this.field()?.choices ?? []).map((choice) => ({ value: choice, label: choice })),
  );

  readonly problem = computed<string | null>(() => {
    if (!this.fieldPath()) return 'Pick a field.';
    if (this.fields() && !this.field()) return 'That field is gone — pick another.';
    const value = this.value();
    const empty =
      value === undefined ||
      value === null ||
      value === '' ||
      (Array.isArray(value) && value.length === 0);
    return empty ? 'Set the value.' : null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onFieldChange(path: string): void {
    if (path === this.fieldPath()) return;
    // Another field may take another type of value — start it empty.
    this.configChange.emit({ field_path: path, value: undefined });
  }
  onTextChange(value: string): void {
    this.configChange.emit({ value: value || undefined });
  }
  onNumberChange(value: number | null): void {
    this.configChange.emit({
      value: typeof value === 'number' && Number.isFinite(value) ? value : undefined,
    });
  }
  onBooleanChange(value: string): void {
    this.configChange.emit({ value: value === 'true' });
  }
  onChoiceToggle(choice: string, event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    const picked = this.multiValue().filter((c) => c !== choice);
    if (checked) picked.push(choice);
    this.configChange.emit({ value: picked.length > 0 ? picked : undefined });
  }
}
