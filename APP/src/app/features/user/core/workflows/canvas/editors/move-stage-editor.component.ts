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
import { FormsModule } from '@angular/forms';
import { catchError, of } from 'rxjs';

import { LOST_REASON_OPTIONS } from '../../../leads/update-status-modal.component';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { LeadStage, WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode } from '../canvas-state.service';

/** The reasons without the modal's "choose" placeholder row. */
const REASONS: ReadonlyArray<MobileSelectOption> = LOST_REASON_OPTIONS.filter((o) => o.value);

/**
 * `record.update_lead_stage` — the engine's `MoveStageConfig`: pick a
 * stage of the leads pipeline; a Lost stage also needs the reason (and
 * words for "Other"), as on the board. The move runs like a card drag:
 * status kept in sync, won / lost stamped, `lead.status_changed` sent.
 */
@Component({
  selector: 'app-move-stage-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './move-stage-editor.component.html',
})
export class MoveStageEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly reasonOptions = REASONS;

  /** The pipeline's stages; `null` while loading. */
  private readonly stages = toSignal(
    inject(WorkflowsApiService)
      .listLeadStages()
      .pipe(catchError(() => of<LeadStage[]>([]))),
    { initialValue: null },
  );

  readonly stageOptions = computed<MobileSelectOption[] | null>(
    () =>
      this.stages()?.map((s) => ({
        value: s.key,
        label: s.name,
        description: s.is_won ? 'Won' : s.is_lost ? 'Lost' : undefined,
      })) ?? null,
  );

  readonly stageKey = computed<string>(
    () => (this.node().config?.['pipeline_stage'] as string | undefined) ?? '',
  );
  readonly stage = computed<LeadStage | null>(
    () => this.stages()?.find((s) => s.key === this.stageKey()) ?? null,
  );
  readonly lostReason = computed<string>(
    () => (this.node().config?.['lost_reason'] as string | undefined) ?? '',
  );
  readonly lostReasonOther = computed<string>(
    () => (this.node().config?.['lost_reason_other'] as string | undefined) ?? '',
  );

  readonly problem = computed<string | null>(() => {
    if (!this.stageKey()) return 'Pick a stage.';
    if (this.stages() && !this.stage()) return 'That stage is gone — pick another.';
    if (this.stage()?.is_lost) {
      if (!this.lostReason()) return 'Pick why the lead was lost.';
      if (this.lostReason() === 'other' && !this.lostReasonOther().trim()) {
        return 'Say why the lead was lost.';
      }
    }
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onStageChange(key: string): void {
    const lost = this.stages()?.find((s) => s.key === key)?.is_lost ?? false;
    // A reason only goes with a Lost stage.
    this.configChange.emit(
      lost
        ? { pipeline_stage: key }
        : { pipeline_stage: key, lost_reason: undefined, lost_reason_other: undefined },
    );
  }
  onReasonChange(reason: string): void {
    this.configChange.emit(
      reason === 'other'
        ? { lost_reason: reason }
        : { lost_reason: reason, lost_reason_other: undefined },
    );
  }
  onReasonOtherChange(value: string): void {
    this.configChange.emit({ lost_reason_other: value || undefined });
  }
}
