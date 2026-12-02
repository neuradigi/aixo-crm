import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { CanvasNode } from '../canvas-state.service';
import { UserRef, UserRefPickerComponent } from './user-ref-picker.component';

/** Engine bounds (`CreateAppointmentConfig`). */
const MAX_START_HOURS = 24 * 90;
const MIN_DURATION = 5;
const MAX_DURATION = 24 * 60;

/**
 * `record.create_appointment` — the engine's `CreateAppointmentConfig`:
 * title, with whom (`UserRef`, required — an appointment needs someone),
 * how many hours from now it starts, how long, and where.
 */
@Component({
  selector: 'app-create-appointment-editor',
  standalone: true,
  imports: [FormsModule, UserRefPickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './create-appointment-editor.component.html',
})
export class CreateAppointmentEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly maxStartHours = MAX_START_HOURS;
  readonly minDuration = MIN_DURATION;
  readonly maxDuration = MAX_DURATION;

  readonly title = computed<string>(() => (this.node().config?.['title'] as string) ?? '');
  readonly assignee = computed<UserRef | null>(
    () => (this.node().config?.['assignee'] as UserRef | null) ?? null,
  );
  readonly startInHours = computed<number>(
    () => (this.node().config?.['start_in_hours'] as number) ?? 24,
  );
  readonly durationMin = computed<number>(
    () => (this.node().config?.['duration_min'] as number) ?? 30,
  );
  readonly location = computed<string>(() => (this.node().config?.['location'] as string) ?? '');

  readonly problem = computed<string | null>(() => {
    if (!this.title().trim()) return 'Title is required.';
    if (!this.assignee()) return 'Pick who the appointment is with.';
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onTitleChange(value: string): void {
    this.configChange.emit({ title: value || undefined });
  }
  onAssigneeChange(ref: UserRef | null): void {
    this.configChange.emit({ assignee: ref });
  }
  onStartChange(value: number): void {
    const hours = Number.isFinite(value) ? Math.round(value) : 24;
    this.configChange.emit({ start_in_hours: Math.min(MAX_START_HOURS, Math.max(1, hours)) });
  }
  onDurationChange(value: number): void {
    const minutes = Number.isFinite(value) ? Math.round(value) : 30;
    this.configChange.emit({
      duration_min: Math.min(MAX_DURATION, Math.max(MIN_DURATION, minutes)),
    });
  }
  onLocationChange(value: string): void {
    this.configChange.emit({ location: value || null });
  }
}
