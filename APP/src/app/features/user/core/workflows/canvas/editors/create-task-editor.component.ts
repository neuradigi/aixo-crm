import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';
import { UserRef, UserRefPickerComponent } from './user-ref-picker.component';

const PRIORITY_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'low', label: 'Low' },
  { value: 'med', label: 'Normal' },
  { value: 'high', label: 'High' },
];

const NO_LINK = 'none';
const LINK_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'lead', label: 'The lead' },
  { value: 'contact', label: 'The contact' },
  { value: NO_LINK, label: 'Nothing' },
];

/**
 * `record.create_task` — the engine's `CreateTaskConfig`: title,
 * description, due in days, priority, what the task is linked to and
 * who it's for (`UserRef`; nobody = unassigned).
 */
@Component({
  selector: 'app-create-task-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent, UserRefPickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './create-task-editor.component.html',
})
export class CreateTaskEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly priorityOptions = PRIORITY_OPTIONS;
  readonly linkOptions = LINK_OPTIONS;

  readonly title = computed<string>(() => (this.node().config?.['title'] as string) ?? '');
  readonly description = computed<string>(
    () => (this.node().config?.['description'] as string) ?? '',
  );
  readonly dueInDays = computed<number>(() => (this.node().config?.['due_in_days'] as number) ?? 1);
  readonly priority = computed<string>(() => (this.node().config?.['priority'] as string) ?? 'med');
  readonly link = computed<string>(
    () => (this.node().config?.['related_to'] as string | null) ?? NO_LINK,
  );
  readonly assignee = computed<UserRef | null>(
    () => (this.node().config?.['assignee'] as UserRef | null) ?? null,
  );

  constructor() {
    effect(() => this.validityChange.emit(this.title().trim().length > 0));
  }

  onTitleChange(value: string): void {
    this.configChange.emit({ title: value || undefined });
  }
  onDescriptionChange(value: string): void {
    this.configChange.emit({ description: value || null });
  }
  onDueChange(value: number): void {
    this.configChange.emit({ due_in_days: Number.isFinite(value) ? Math.max(0, value) : 1 });
  }
  onPriorityChange(value: string): void {
    this.configChange.emit({ priority: value });
  }
  onLinkChange(value: string): void {
    this.configChange.emit({ related_to: value === NO_LINK ? null : value });
  }
  onAssigneeChange(ref: UserRef | null): void {
    this.configChange.emit({ assignee: ref });
  }
}
