import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';

/** Handles `record.update_contact_field` and `record.update_lead_field`.
 *  The dispatcher passes the right node — entity is inferred from
 *  `node.type` and not editable here. Writes `field_path`, the key the
 *  engine reads. */

const VALUE_SOURCES = [
  { value: 'literal', label: 'Literal value' },
  { value: 'trigger_payload', label: 'From trigger payload (dotted path)' },
  { value: 'context', label: 'From run context (dotted path)' },
] as const;

@Component({
  selector: 'app-update-field-editor',
  standalone: true,
  imports: [CommonModule, FormsModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './update-field-editor.component.html',
})
export class UpdateFieldEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly valueSources = VALUE_SOURCES;

  readonly valueSourceOptions = computed<MobileSelectOption[]>(() =>
    this.valueSources.map((s) => ({ value: s.value, label: s.label })),
  );

  readonly entity = computed<string>(() =>
    this.node().type === 'record.update_lead_field' ? 'lead' : 'contact',
  );

  readonly fieldKey = computed<string>(() => (this.node().config?.['field_path'] as string) ?? '');

  readonly valueSource = computed<string>(
    () => (this.node().config?.['value_source'] as string) ?? 'literal',
  );

  readonly value = computed<string>(() => String(this.node().config?.['value'] ?? ''));

  constructor() {
    effect(() => {
      this.validityChange.emit(this.fieldKey().trim().length > 0 && this.value().length > 0);
    });
  }

  onFieldKeyChange(v: string): void {
    this.configChange.emit({ field_path: v });
  }
  onValueSourceChange(v: string): void {
    this.configChange.emit({ value_source: v });
  }
  onValueChange(v: string): void {
    this.configChange.emit({ value: v });
  }
}
