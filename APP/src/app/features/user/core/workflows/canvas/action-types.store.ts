import { Injectable, computed, inject, signal } from '@angular/core';

import { ActionTypeOption, WorkflowsApiService } from '../workflows-api.service';

/** Shown when a saved step's type isn't one the engine registers —
 *  an old canvas name, or a step that has been removed. */
const UNKNOWN_STEP_REASON =
  "The workflow engine doesn't recognise this step (an old or removed step type). " +
  'Delete it and add the step again from the palette.';

/**
 * The engine's step contract (`GET /workflows/action-types`,
 * `tasks/workflow-builder-contract` D3), loaded once per session.
 *
 * The palette only offers steps the engine can run and the user may
 * use; the node editor shows why a saved step can't run instead of an
 * editor for it. If the list can't be loaded, the palette falls back
 * to the static node registry — the server still refuses anything that
 * can't go live.
 */
@Injectable({ providedIn: 'root' })
export class ActionTypesStore {
  private readonly api = inject(WorkflowsApiService);

  private readonly byType = signal<ReadonlyMap<string, ActionTypeOption> | null>(null);
  private readonly failed = signal(false);
  private requested = false;

  readonly ready = computed(() => this.byType() !== null || this.failed());

  load(): void {
    if (this.requested) return;
    this.requested = true;
    this.api.listActionTypes().subscribe({
      next: (rows) => this.byType.set(new Map(rows.map((row) => [row.type, row]))),
      error: () => {
        this.requested = false;
        this.failed.set(true);
      },
    });
  }

  /** May the user drop this step type onto the canvas? */
  canAdd(type: string): boolean {
    if (isTrigger(type) || this.failed()) return true;
    const spec = this.byType()?.get(type);
    return !!spec && spec.available && spec.permitted;
  }

  /** Why a saved step can't run at all, or `null` (also `null` until
   *  the list has loaded, so nothing flickers). */
  cantRunReason(type: string): string | null {
    const map = this.byType();
    if (map === null || isTrigger(type)) return null;
    const spec = map.get(type);
    if (!spec) return UNKNOWN_STEP_REASON;
    if (!spec.available) return spec.unavailable_reason ?? "This step can't run yet.";
    return null;
  }

  /** The step runs, but this user may not put it in a live workflow. */
  notPermitted(type: string): boolean {
    const spec = this.byType()?.get(type);
    return !!spec && spec.available && !spec.permitted;
  }
}

function isTrigger(type: string): boolean {
  return type === 'trigger' || type.startsWith('trigger.');
}
