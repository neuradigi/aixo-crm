import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { catchError, map, of } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { WorkflowRead, WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';

/** The list endpoint's page cap. */
const WORKFLOW_PAGE = 200;

/**
 * `lifecycle.enroll_in_workflow` / `remove_from_workflow` — pick another
 * workflow of the company (not this one, not archived). Saves the
 * engine's `WorkflowTargetConfig` (`workflow_id`). A workflow that isn't
 * on doesn't take new contacts (the run skips); enrol loops are refused
 * when this workflow goes live.
 */
@Component({
  selector: 'app-enroll-editor',
  standalone: true,
  imports: [MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './enroll-editor.component.html',
})
export class EnrollEditorComponent {
  private readonly state = inject(CanvasStateService);

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly isEnroll = computed(() => this.node().type === 'lifecycle.enroll_in_workflow');
  readonly workflowId = computed(
    () => (this.node().config?.['workflow_id'] as string | undefined) ?? '',
  );

  private readonly workflows = toSignal(
    inject(WorkflowsApiService)
      .list({ limit: WORKFLOW_PAGE })
      .pipe(
        map((page) => page.items.filter((w) => w.status !== 'archived')),
        catchError(() => of<WorkflowRead[]>([])),
      ),
    { initialValue: null },
  );

  /** Other workflows; `null` while loading. */
  readonly options = computed<MobileSelectOption[] | null>(() => {
    const workflows = this.workflows();
    if (workflows === null) return null;
    const self = this.state.workflowId();
    return workflows
      .filter((w) => w.id !== self)
      .map((w) => ({
        value: w.id,
        label: w.name,
        description: w.status === 'active' ? undefined : `${w.status} — not taking contacts`,
      }));
  });

  readonly problem = computed<string | null>(() => {
    if (!this.workflowId()) return 'Pick a workflow.';
    if (this.workflowId() === this.state.workflowId()) return 'Pick another workflow.';
    const options = this.options();
    if (options && !options.some((o) => o.value === this.workflowId())) {
      return 'That workflow is gone or archived.';
    }
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onWorkflowChange(workflowId: string): void {
    this.configChange.emit({ workflow_id: workflowId });
  }
}
