import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';

import { CanvasNode } from '../canvas-state.service';

/**
 * `lifecycle.mark_converted` / `lifecycle.mark_unsubscribed` — nothing to
 * set (the engine's `NoSettings`): the step works on the run's lead or
 * contact. Says what it does.
 */
@Component({
  selector: 'app-lifecycle-editor',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './lifecycle-editor.component.html',
})
export class LifecycleEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly isConvert = computed(() => this.node().type === 'lifecycle.mark_converted');

  constructor() {
    effect(() => this.validityChange.emit(true));
  }
}
