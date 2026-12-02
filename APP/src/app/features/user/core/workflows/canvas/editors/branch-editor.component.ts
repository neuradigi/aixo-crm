import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';

import { ConditionAst } from '../../../shared/condition-builder/condition-ast';
import { ConditionBuilderComponent } from '../../../shared/condition-builder/condition-builder.component';
import { WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';
import { conditionFieldsFor } from './condition-fields';

/** The one arm the editor writes; no match → the `else` edge. */
const YES_LABEL = 'yes';

/**
 * `branch.if` editor — "when these conditions match take the yes exit,
 * otherwise the else exit". Saves `config.branches` as one `yes` arm
 * (the engine's `BranchIfConfig`). The conditions test the trigger
 * event's fields; at run time they're checked against the lead's and
 * contact's current values (`flow_control._condition_root`).
 */
@Component({
  selector: 'app-branch-editor',
  standalone: true,
  imports: [ConditionBuilderComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './branch-editor.component.html',
})
export class BranchEditorComponent {
  private readonly state = inject(CanvasStateService);

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly eventType = computed(() => this.state.triggerEventType());

  private readonly conditionFields = conditionFieldsFor(
    inject(WorkflowsApiService),
    this.eventType,
  );
  readonly fields = this.conditionFields.fields;
  readonly loadOptions = this.conditionFields.loadOptions;

  readonly conditions = computed<ConditionAst | null>(() => {
    const branches = this.node().config?.['branches'];
    const first = Array.isArray(branches)
      ? (branches[0] as Record<string, unknown> | undefined)
      : undefined;
    return (first?.['conditions'] as ConditionAst | undefined) ?? null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.conditions() !== null));
  }

  onConditionsChange(conditions: ConditionAst | null): void {
    this.configChange.emit({
      branches: [conditions ? { label: YES_LABEL, conditions } : { label: YES_LABEL }],
    });
  }
}
