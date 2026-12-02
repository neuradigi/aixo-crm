import { Signal } from '@angular/core';
import { toObservable, toSignal } from '@angular/core/rxjs-interop';
import { Observable, catchError, of, switchMap } from 'rxjs';

import {
  ConditionField,
  ConditionFieldOption,
} from '../../../shared/condition-builder/condition-ast';
import { WorkflowsApiService } from '../../workflows-api.service';

/**
 * Field list + value loader for the shared condition builder on a
 * trigger event (`GET /workflows/condition-fields`). Call from an
 * injection context (a field initializer). The fields reload when the
 * event changes; an event without a catalogue entry has none.
 */
export function conditionFieldsFor(
  api: WorkflowsApiService,
  eventType: Signal<string>,
): {
  fields: Signal<ConditionField[]>;
  loadOptions: (path: string) => Observable<ConditionFieldOption[]>;
} {
  const fields = toSignal(
    toObservable(eventType).pipe(
      switchMap((type) =>
        type
          ? api.listConditionFields(type).pipe(catchError(() => of([] as ConditionField[])))
          : of([] as ConditionField[]),
      ),
    ),
    { initialValue: [] as ConditionField[] },
  );
  return {
    fields,
    loadOptions: (path) => api.listConditionFieldValues(eventType(), path),
  };
}
