import { ChangeDetectionStrategy, Component, computed, inject, input, output } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { catchError, of } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { Assignees, WorkflowsApiService } from '../../workflows-api.service';

/** "Which user" for a step — the engine's `UserRef`
 *  (`tasks/workflow-builder-contract` D12). */
export interface UserRef {
  kind: 'lead_owner' | 'contact_owner' | 'workflow_creator' | 'user';
  user_id?: string;
}

const NOBODY = '__nobody__';
const USER_PREFIX = 'user:';

const RECORD_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'lead_owner', label: 'Lead owner', group: 'From the record' },
  { value: 'contact_owner', label: 'Contact owner', group: 'From the record' },
  { value: 'workflow_creator', label: 'Workflow creator', group: 'From the record' },
];

/**
 * Picks a `UserRef`: the lead's / contact's owner or the workflow's
 * creator (read when the step runs — nobody there means the step is
 * skipped, never someone else), or a person from the team
 * (`GET /workflows/assignees`, active members). With `allowNobody` the
 * first option clears it (`null`).
 */
@Component({
  selector: 'app-user-ref-picker',
  standalone: true,
  imports: [MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <crm-mobile-select
      [options]="options()"
      [value]="selected()"
      [searchable]="true"
      placeholder="Pick who"
      [ariaLabel]="ariaLabel()"
      (valueChange)="pick($event)"
    />
    @if (gone()) {
      <p class="mt-1 text-[10px] text-amber-600 dark:text-amber-400">
        That person is no longer in your team — pick someone else.
      </p>
    } @else if (value() && value()!.kind !== 'user') {
      <p class="mt-1 text-[10px] text-muted">
        Read when the step runs. If there's nobody, the step is skipped.
      </p>
    }
  `,
})
export class UserRefPickerComponent {
  readonly value = input<UserRef | null>(null);
  readonly allowNobody = input(false);
  readonly nobodyLabel = input('Nobody');
  readonly ariaLabel = input('Person');
  readonly valueChange = output<UserRef | null>();

  private readonly assignees = toSignal(
    inject(WorkflowsApiService)
      .listAssignees()
      .pipe(catchError(() => of<Assignees>({ roles: [], users: [] }))),
    { initialValue: null },
  );

  readonly options = computed<MobileSelectOption[]>(() => [
    ...(this.allowNobody() ? [{ value: NOBODY, label: this.nobodyLabel() }] : []),
    ...RECORD_OPTIONS,
    ...(this.assignees()?.users ?? []).map((user) => ({
      value: USER_PREFIX + user.id,
      label: user.name,
      description: user.email ?? undefined,
      group: 'People',
    })),
  ]);

  readonly selected = computed(() => {
    const ref = this.value();
    if (!ref) return this.allowNobody() ? NOBODY : '';
    return ref.kind === 'user' ? USER_PREFIX + (ref.user_id ?? '') : ref.kind;
  });

  readonly gone = computed(() => {
    const ref = this.value();
    const assignees = this.assignees();
    return (
      ref?.kind === 'user' &&
      assignees !== null &&
      !assignees.users.some((user) => user.id === ref.user_id)
    );
  });

  pick(value: string): void {
    if (value === NOBODY) {
      this.valueChange.emit(null);
    } else if (value.startsWith(USER_PREFIX)) {
      this.valueChange.emit({ kind: 'user', user_id: value.slice(USER_PREFIX.length) });
    } else {
      this.valueChange.emit({ kind: value as UserRef['kind'] });
    }
  }
}
