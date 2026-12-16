import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../../../../environments/environment';
import { buildHttpParams } from '../shared/services/query-builder';

/**
 * Activity types mirror `ActivityType` from
 * `api/src/app/core/activities/models.py`. Keep these in sync — adding
 * a new value here without the backend enum picking it up will not
 * make the new value safe to send.
 *
 * All 9 backend enum values are listed so the timeline component can
 * render every row the API returns — a missing value silently blows
 * up the `<lucide-icon>` binding on that row AND (worse) halts the
 * `@for` render for every row after it, which is why "Add note just
 * refreshed" until this list matched the backend.
 *
 * A lead's timeline also carries two entries that aren't stored
 * activities: `created` (where the lead came from) and `workflow` (a
 * workflow run and its steps — `WorkflowRunPayload`).
 */
export type ActivityType =
  | 'note'
  | 'call'
  | 'email'
  | 'whatsapp'
  | 'status_change'
  | 'task'
  | 'reassign'
  | 'convert'
  | 'reschedule'
  | 'created'
  | 'workflow';

/** One step of a workflow run on a lead's timeline. */
export interface WorkflowRunStep {
  label: string;
  status: 'pending' | 'running' | 'completed' | 'skipped' | 'errored';
  skip_reason: string | null;
}

/** Payload of a `workflow` timeline entry. */
export interface WorkflowRunPayload {
  workflow_id: string;
  workflow_name: string;
  run_id: string;
  status: string;
  steps: WorkflowRunStep[];
}

export interface Activity {
  id: string;
  org_id: string;
  entity_type: string;
  entity_id: string;
  type: ActivityType;
  payload: Record<string, unknown>;
  user_id: string | null;
  created_at: string;
}

export interface ActivityListResponse {
  items: Activity[];
  total: number;
  page: number;
  size: number;
}

@Injectable({ providedIn: 'root' })
export class ActivitiesApiService {
  private readonly http = inject(HttpClient);
  private readonly base = `${environment.apiBaseUrl}/activities`;

  list(
    entityType: string,
    entityId: string,
    page = 1,
    size = 50,
  ): Observable<ActivityListResponse> {
    const params = buildHttpParams({
      entity_type: entityType,
      entity_id: entityId,
      page,
      size,
    });
    return this.http.get<ActivityListResponse>(this.base, { params });
  }

  /**
   * Manual notes only — other activity types are server-emitted from
   * inside the backend (call ended, status changed, …) and rejected by
   * the API when posted from the browser.
   */
  createNote(entityType: string, entityId: string, text: string): Observable<Activity> {
    return this.http.post<Activity>(this.base, {
      entity_type: entityType,
      entity_id: entityId,
      type: 'note',
      payload: { text },
    });
  }
}
