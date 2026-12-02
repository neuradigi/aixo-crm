import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { CanvasNode } from '../canvas-state.service';
import { UserRef, UserRefPickerComponent } from './user-ref-picker.component';

/**
 * `flow_control.notify_user` — the engine's `NotifyUserConfig`: an
 * in-app notification to one person (`UserRef`) with a title and an
 * optional body.
 */
@Component({
  selector: 'app-notify-user-editor',
  standalone: true,
  imports: [FormsModule, UserRefPickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './notify-user-editor.component.html',
})
export class NotifyUserEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly recipient = computed<UserRef | null>(
    () => (this.node().config?.['recipient'] as UserRef | null) ?? null,
  );
  readonly title = computed<string>(() => (this.node().config?.['title'] as string) ?? '');
  readonly body = computed<string>(() => (this.node().config?.['body'] as string) ?? '');

  readonly problem = computed<string | null>(() => {
    if (!this.recipient()) return 'Pick who to notify.';
    if (!this.title().trim()) return 'Title is required.';
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onRecipientChange(ref: UserRef | null): void {
    this.configChange.emit({ recipient: ref });
  }
  onTitleChange(value: string): void {
    this.configChange.emit({ title: value || undefined });
  }
  onBodyChange(value: string): void {
    this.configChange.emit({ body: value || null });
  }
}
