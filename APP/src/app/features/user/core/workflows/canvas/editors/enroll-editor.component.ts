import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { CanvasNode } from '../canvas-state.service';

/**
 * Handles `lifecycle.enroll_in_workflow` and
 * `lifecycle.remove_from_workflow`. Both take the target workflow's id
 * (`workflow_id`, the key the engine reads).
 */

@Component({
  selector: 'app-enroll-editor',
  standalone: true,
  imports: [CommonModule, FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './enroll-editor.component.html',
})
export class EnrollEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly type = computed(() => this.node().type);

  readonly targetId = computed<string>(() => (this.node().config?.['workflow_id'] as string) ?? '');

  constructor() {
    effect(() => this.validityChange.emit(this.targetId().trim().length > 0));
  }

  isEnroll(): boolean {
    return this.type() === 'lifecycle.enroll_in_workflow';
  }

  onTargetChange(v: string): void {
    this.configChange.emit({ workflow_id: v });
  }
}
