import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { CanvasNode } from '../canvas-state.service';

/** `flow_control.goal` — the engine's `GoalConfig`: a run that reaches
 *  this step counts as converted; the name is optional. */
@Component({
  selector: 'app-goal-editor',
  standalone: true,
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './goal-editor.component.html',
})
export class GoalEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly name = computed<string>(() => (this.node().config?.['name'] as string) ?? '');

  constructor() {
    effect(() => this.validityChange.emit(true));
  }

  onNameChange(value: string): void {
    this.configChange.emit({ name: value.trim() ? value : undefined });
  }
}
