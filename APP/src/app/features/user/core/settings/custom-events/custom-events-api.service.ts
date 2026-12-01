import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../../../../../environments/environment';

export type ScheduleType = 'manual' | 'date_field';
export type ScheduleSource = 'system' | 'custom';
export type RecurringMode = 'none' | 'yearly' | 'monthly';
export type EntityType = 'contact' | 'lead' | 'appointment';

/** Row from GET /custom-events/entities. */
export interface EntityOption {
  key: EntityType;
  label: string;
}

/** Sub-payload present when `schedule_type === 'date_field'`. */
export interface ScheduleConfig {
  source: ScheduleSource;
  field_ref: string;
  offset_days: number;
  recurring: RecurringMode;
  hour_local: number;
  /** Minute of the hour, 0..55 in 5-minute steps (sweep grain). */
  minute_local: number;
}

/** Row from GET /custom-events/date-field-catalog. */
export interface DateFieldCatalogEntry {
  source: ScheduleSource;
  field_ref: string;
  label: string;
  group: 'System fields' | 'Custom fields';
  recurring_hint: RecurringMode;
}

/** Row projection returned by GET /custom-events. */
export interface CustomEvent {
  id: string;
  event_key: string;
  name: string;
  description: string | null;
  created_by_user_id: string | null;
  created_at: string;
  updated_at: string;
  fires_last_30d: number;
  workflows_using_count: number;
  entity_type: EntityType;
  schedule_type: ScheduleType;
  schedule: ScheduleConfig | null;
  /** Human label of the scheduled date field ("Deleted field" once it
   *  is gone); null for manual events. */
  schedule_field_label: string | null;
}

/** Payload for POST /custom-events. The server derives `event_key` from
 *  `name`. `entity_type` is immutable after creation — switching entity
 *  would invalidate the field binding. */
export interface CustomEventCreate {
  name: string;
  description?: string | null;
  entity_type?: EntityType;
  schedule_type?: ScheduleType;
  schedule?: ScheduleConfig | null;
}

export interface CustomEventUpdate {
  name?: string;
  description?: string | null;
  schedule_type?: ScheduleType;
  schedule?: ScheduleConfig | null;
}

export interface CustomEventFireRequest {
  contact_id?: string | null;
  payload?: Record<string, unknown> | null;
}

export interface CustomEventFireResponse {
  occurrence_id: string;
  event_type: string;
  fired_at: string;
}

export interface CustomEventOccurrence {
  id: string;
  event_id: string;
  contact_id: string | null;
  fired_by_user_id: string | null;
  payload: Record<string, unknown>;
  fired_at: string;
}

/** Contact-timeline row — joined with the event definition so the
 *  UI renders "<name> was logged on <fired_at>" without a second
 *  round-trip. */
export interface ContactCustomEventOccurrence {
  id: string;
  event_id: string;
  event_key: string;
  event_name: string;
  fired_at: string;
  fired_by_user_id: string | null;
  payload: Record<string, unknown>;
}

@Injectable({ providedIn: 'root' })
export class CustomEventsApiService {
  private readonly http = inject(HttpClient);
  private readonly base = `${environment.apiBaseUrl}/custom-events`;

  list(entity?: EntityType): Observable<CustomEvent[]> {
    return this.http.get<CustomEvent[]>(this.base, {
      params: entity ? { entity } : {},
    });
  }

  get(id: string): Observable<CustomEvent> {
    return this.http.get<CustomEvent>(`${this.base}/${id}`);
  }

  create(payload: CustomEventCreate): Observable<CustomEvent> {
    return this.http.post<CustomEvent>(this.base, payload);
  }

  update(id: string, payload: CustomEventUpdate): Observable<CustomEvent> {
    return this.http.put<CustomEvent>(`${this.base}/${id}`, payload);
  }

  delete(id: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/${id}`);
  }

  fire(id: string, payload: CustomEventFireRequest): Observable<CustomEventFireResponse> {
    return this.http.post<CustomEventFireResponse>(`${this.base}/${id}/fire`, payload);
  }

  listOccurrences(id: string, limit = 100): Observable<CustomEventOccurrence[]> {
    return this.http.get<CustomEventOccurrence[]>(`${this.base}/${id}/occurrences`, {
      params: { limit: String(limit) },
    });
  }

  listForContact(contactId: string, limit = 50): Observable<ContactCustomEventOccurrence[]> {
    return this.http.get<ContactCustomEventOccurrence[]>(`${this.base}/by-contact/${contactId}`, {
      params: { limit: String(limit) },
    });
  }

  /** Every date/datetime field an event can subscribe to on the
   *  chosen entity, grouped by source. Feeds the create-event modal's
   *  fire-schedule picker. */
  listDateFieldCatalog(entity: EntityType = 'contact'): Observable<DateFieldCatalogEntry[]> {
    return this.http.get<DateFieldCatalogEntry[]>(`${this.base}/date-field-catalog`, {
      params: { entity },
    });
  }

  /** Every entity type a custom event can bind to. Small static list
   *  today (contact / lead / appointment) but sourced from the API so
   *  future additions surface automatically. */
  listEntities(): Observable<EntityOption[]> {
    return this.http.get<EntityOption[]>(`${this.base}/entities`);
  }
}
