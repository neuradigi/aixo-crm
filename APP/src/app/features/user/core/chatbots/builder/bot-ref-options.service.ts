import { Injectable, Signal, WritableSignal, inject, signal } from '@angular/core';
import { Observable, map, tap } from 'rxjs';

import { extractApiError } from '@core/services/api-error.util';

import { AiAssistantsApiService } from '../../ai-assistants/ai-assistants-api.service';
import { PipelinesApiService } from '../../pipelines/pipelines-api.service';
import { MobileSelectOption } from '../../shared/forms/mobile-select.component';
import { UsersDirectoryService } from '../../shared/services/users-directory.service';
import { TemplatesApiService } from '../../templates/templates-api.service';
import { ChatbotsApiService } from '../chatbots-api.service';
import { RefSource } from './node-type-registry';

export interface RefOptionsState {
  status: 'idle' | 'loading' | 'ready' | 'error';
  options: MobileSelectOption[];
  error: string | null;
}

const IDLE: RefOptionsState = { status: 'idle', options: [], error: null };

/**
 * Option lists for the builder's reference pickers (templates, teammates,
 * bots, AI assistants, lead stages) — so node fields offer a searchable
 * dropdown instead of a pasted UUID. One request per source per session;
 * `ensure()` is idempotent, and a failed load can be retried.
 */
@Injectable({ providedIn: 'root' })
export class BotRefOptionsService {
  private readonly templatesApi = inject(TemplatesApiService);
  private readonly usersDir = inject(UsersDirectoryService);
  private readonly chatbotsApi = inject(ChatbotsApiService);
  private readonly assistantsApi = inject(AiAssistantsApiService);
  private readonly pipelinesApi = inject(PipelinesApiService);

  private readonly states: Record<RefSource, WritableSignal<RefOptionsState>> = {
    template: signal(IDLE),
    user: signal(IDLE),
    chatbot: signal(IDLE),
    ai_assistant: signal(IDLE),
    lead_stage: signal(IDLE),
  };

  /** Body text per template id, from the last template load — the
   *  Template node offers one input per `{{n}}` slot in it. */
  private readonly templateBodies = signal<Record<string, string>>({});

  state(source: RefSource): Signal<RefOptionsState> {
    return this.states[source].asReadonly();
  }

  templateBody(templateId: string): string | null {
    return this.templateBodies()[templateId] ?? null;
  }

  /** Start loading `source` unless it is already loading / loaded. */
  ensure(source: RefSource): void {
    const st = this.states[source];
    if (st().status === 'loading' || st().status === 'ready') return;
    st.set({ status: 'loading', options: [], error: null });
    this.fetch(source).subscribe({
      next: (options) => st.set({ status: 'ready', options, error: null }),
      error: (err) =>
        st.set({
          status: 'error',
          options: [],
          error: extractApiError(err) ?? 'Could not load options.',
        }),
    });
  }

  private fetch(source: RefSource): Observable<MobileSelectOption[]> {
    switch (source) {
      case 'template':
        // Only what the bot can actually send: active WhatsApp templates
        // Meta has approved.
        return this.templatesApi
          .list({ is_active: true, channel: 'whatsapp', external_status: 'approved', limit: 200 })
          .pipe(
            tap((resp) =>
              this.templateBodies.set(
                Object.fromEntries(resp.items.map((t) => [t.id, t.body_text ?? ''])),
              ),
            ),
            map((resp) =>
              resp.items
                .map((t) => ({ value: t.id, label: t.name }))
                .sort((a, b) => a.label.localeCompare(b.label)),
            ),
          );
      case 'user':
        return this.usersDir.list().pipe(
          map((users) =>
            users
              .filter((u) => u.is_active)
              .map((u) => ({ value: u.id, label: u.full_name || u.email }))
              .sort((a, b) => a.label.localeCompare(b.label)),
          ),
        );
      case 'chatbot':
        return this.chatbotsApi.list({ limit: 200, offset: 0 }).pipe(
          map((bots) =>
            bots
              .filter((b) => b.status !== 'archived')
              .map((b) => ({
                value: b.id,
                label: b.status === 'live' ? b.name : `${b.name} (${b.status})`,
              }))
              .sort((a, b) => a.label.localeCompare(b.label)),
          ),
        );
      case 'ai_assistant':
        return this.assistantsApi.list({ limit: 100 }).pipe(
          map((resp) =>
            resp.items
              .filter((a) => a.status !== 'archived')
              .map((a) => ({
                value: a.id,
                label: a.status === 'active' ? a.name : `${a.name} (${a.status})`,
              }))
              .sort((a, b) => a.label.localeCompare(b.label)),
          ),
        );
      case 'lead_stage':
        // `create_lead` stores the stage KEY of the leads pipeline.
        return this.pipelinesApi
          .getByKey('leads')
          .pipe(
            map((p) =>
              [...p.stages]
                .sort((a, b) => a.display_order - b.display_order)
                .map((s) => ({ value: s.key, label: s.name })),
            ),
          );
    }
  }
}
