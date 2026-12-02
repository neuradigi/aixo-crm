import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { CanvasNode } from '../canvas-state.service';

/** `record.create_note` — the engine's `CreateNoteConfig`: a note on the
 *  run's contact timeline; the text may hold variables. */
@Component({
  selector: 'app-create-note-editor',
  standalone: true,
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './create-note-editor.component.html',
})
export class CreateNoteEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly body = computed<string>(() => (this.node().config?.['body'] as string) ?? '');

  constructor() {
    effect(() => this.validityChange.emit(this.body().trim().length > 0));
  }

  onBodyChange(value: string): void {
    this.configChange.emit({ body: value || undefined });
  }
}
