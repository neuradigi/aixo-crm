import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  input,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { HttpErrorResponse } from '@angular/common/http';
import { LucideAngularModule } from 'lucide-angular';

import {
  Activity,
  ActivityType,
  ActivitiesApiService,
  WorkflowRunPayload,
  WorkflowRunStep,
} from './activities-api.service';
import { RelativeTimePipe } from './relative-time.pipe';
import type { LucideIconName } from '../shared/icons';
import { UserMini, UsersDirectoryService } from '../shared/services/users-directory.service';
import { extractApiError } from '@core/services/api-error.util';

/**
 * Reusable vertical timeline of activities for any tenant-scoped entity.
 *
 * Inputs are intentionally minimal — `(entityType, entityId)` only —
 * so this same component will back the Activities tab for Leads
 * (Step 2.12), Walk-ins, and any future entity. No knowledge of
 * "contact" lives here.
 *
 * Rows are grouped by local calendar day, latest day first.
 *
 * `reload()` is exposed so a parent (e.g. the add-note button) can
 * tell the timeline to re-pull after it adds a row optimistically.
 */
type TypeMeta = { icon: LucideIconName; label: string; ringClass: string };

const TYPE_META: Record<ActivityType, TypeMeta> = {
  note: {
    icon: 'sticky-note',
    label: 'Note',
    ringClass: 'bg-amber-100 text-amber-700 ring-amber-200',
  },
  call: {
    icon: 'phone',
    label: 'Call',
    ringClass: 'bg-sky-100 text-sky-700 ring-sky-200',
  },
  email: {
    icon: 'mail',
    label: 'Email',
    ringClass: 'bg-indigo-100 text-indigo-700 ring-indigo-200',
  },
  whatsapp: {
    icon: 'message-circle',
    label: 'WhatsApp',
    ringClass: 'bg-emerald-100 text-emerald-700 ring-emerald-200',
  },
  status_change: {
    icon: 'arrow-right',
    label: 'Status changed',
    ringClass: 'bg-violet-100 text-violet-700 ring-violet-200',
  },
  task: {
    icon: 'check',
    label: 'Task',
    ringClass: 'bg-surface-2 text-default border-subtle',
  },
  reassign: {
    icon: 'users',
    label: 'Reassigned',
    ringClass: 'bg-blue-100 text-blue-700 ring-blue-200',
  },
  convert: {
    icon: 'refresh-cw',
    label: 'Converted',
    ringClass: 'bg-teal-100 text-teal-700 ring-teal-200',
  },
  reschedule: {
    icon: 'calendar-clock',
    label: 'Rescheduled',
    ringClass: 'bg-orange-100 text-orange-700 ring-orange-200',
  },
  created: {
    icon: 'user-plus',
    label: 'Lead created',
    ringClass: 'bg-lime-100 text-lime-700 ring-lime-200',
  },
  workflow: {
    icon: 'cog',
    label: 'Workflow ran',
    ringClass: 'bg-fuchsia-100 text-fuchsia-700 ring-fuchsia-200',
  },
};

const STEP_STATUS_LABEL: Record<WorkflowRunStep['status'], string> = {
  pending: 'waiting',
  running: 'running',
  completed: 'done',
  skipped: 'skipped',
  errored: 'failed',
};

/** Belt-and-braces fallback for any activity type the backend adds in
 *  the future but the FE hasn't been recompiled to know about yet.
 *  Prevents the "undefined.ringClass" render error that silently halted
 *  every row after the first unknown type. */
const UNKNOWN_TYPE_META: TypeMeta = {
  icon: 'circle-dot',
  label: 'Activity',
  ringClass: 'bg-surface-2 text-muted border-subtle',
};

interface DayGroup {
  day: string;
  label: string;
  items: Activity[];
}

@Component({
  selector: 'app-activity-timeline',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [LucideAngularModule, RelativeTimePipe],
  templateUrl: './activity-timeline.component.html',
})
export class ActivityTimelineComponent {
  private readonly api = inject(ActivitiesApiService);
  private readonly usersDir = inject(UsersDirectoryService);
  private readonly destroyRef = inject(DestroyRef);

  readonly entityType = input.required<string>();
  readonly entityId = input.required<string>();

  protected readonly items = signal<Activity[]>([]);
  protected readonly loading = signal(false);
  protected readonly loadError = signal<string | null>(null);

  /** id → user, populated once per session from the cached
   *  `/users` directory. Used to resolve the raw UUIDs the backend
   *  stores in reassign activity payloads into "Alice → Bob" for
   *  the timeline preview line. */
  private readonly usersById = signal<Map<string, UserMini>>(new Map());

  protected readonly groups = computed<DayGroup[]>(() => {
    const buckets = new Map<string, Activity[]>();
    for (const a of this.items()) {
      const day = this.toLocalDay(a.created_at);
      const bucket = buckets.get(day);
      if (bucket) bucket.push(a);
      else buckets.set(day, [a]);
    }
    return [...buckets.entries()]
      .sort(([a], [b]) => (a < b ? 1 : a > b ? -1 : 0))
      .map(([day, items]) => ({ day, label: this.formatDayLabel(day), items }));
  });

  protected readonly skeletonRows = [0, 1, 2] as const;

  constructor() {
    effect(() => {
      const eType = this.entityType();
      const eId = this.entityId();
      if (!eType || !eId) return;
      this.reload();
    });

    this.usersDir
      .list()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (users) => {
          this.usersById.set(new Map(users.map((u) => [u.id, u])));
        },
        error: () => {
          // Leave the map empty — resolveUserName falls back to a
          // short id fragment so the timeline stays readable.
        },
      });
  }

  /** Public so a sibling component can refresh the timeline. */
  reload(): void {
    const eType = this.entityType();
    const eId = this.entityId();
    if (!eType || !eId) return;
    this.loading.set(true);
    this.loadError.set(null);
    this.api
      .list(eType, eId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (resp) => {
          this.items.set(resp.items);
          this.loading.set(false);
        },
        error: (err: HttpErrorResponse) => {
          this.items.set([]);
          this.loadError.set(extractApiError(err) ?? 'Could not load activities.');
          this.loading.set(false);
        },
      });
  }

  /** Optimistically prepend a freshly-created activity to the list. */
  prepend(activity: Activity): void {
    this.items.update((current) => [activity, ...current]);
  }

  protected meta(type: ActivityType): TypeMeta {
    return TYPE_META[type] ?? UNKNOWN_TYPE_META;
  }

  protected payloadPreview(a: Activity): string {
    const payload = a.payload ?? {};
    const text = (payload as { text?: unknown }).text;
    if (typeof text === 'string' && text.length > 0) return text;
    if (a.type === 'status_change') {
      const from = (payload as { from?: unknown }).from;
      const to = (payload as { to?: unknown }).to;
      if (typeof from === 'string' && typeof to === 'string') {
        return `${from} → ${to}`;
      }
    }
    if (a.type === 'reassign') {
      const from = (payload as { from?: unknown }).from;
      const to = (payload as { to?: unknown }).to;
      const note = (payload as { note?: unknown }).note;
      const fromLabel = this.resolveUserName(from);
      const toLabel = this.resolveUserName(to);
      const line = fromLabel && toLabel ? `${fromLabel} → ${toLabel}` : '';
      return note && typeof note === 'string' ? [line, note].filter(Boolean).join(' · ') : line;
    }
    if (a.type === 'reschedule') {
      const from = (payload as { from?: unknown }).from;
      const to = (payload as { to?: unknown }).to;
      if (typeof from === 'string' && typeof to === 'string') {
        return `${new Date(from).toLocaleString()} → ${new Date(to).toLocaleString()}`;
      }
    }
    if (a.type === 'workflow') {
      return (payload as Partial<WorkflowRunPayload>).workflow_name ?? '';
    }
    if (a.type === 'convert') {
      const to = (payload as { to?: unknown; target?: unknown }).to;
      const target = (payload as { target?: unknown }).target;
      const dest = typeof to === 'string' ? to : typeof target === 'string' ? target : '';
      return dest ? `Converted to ${dest}` : '';
    }
    // Empty for anything with no meaningful payload — the row's title
    // ("Reassigned" / "Task" / etc.) still renders on its own line.
    return '';
  }

  /** A `workflow` entry's steps as "Label — done" / "Label — skipped
   *  (same day duplicate)" lines; empty for every other entry. */
  protected workflowSteps(a: Activity): string[] {
    if (a.type !== 'workflow') return [];
    const steps = (a.payload as Partial<WorkflowRunPayload>).steps ?? [];
    return steps.map((step) => {
      const status = STEP_STATUS_LABEL[step.status] ?? step.status;
      const reason = step.skip_reason ? ` (${step.skip_reason.replace(/_/g, ' ')})` : '';
      return `${step.label} — ${status}${reason}`;
    });
  }

  /** Resolve a reassign payload's `from`/`to` id into a friendly name.
   *  - `null` or missing → "Unassigned" (first assignment or unassign).
   *  - Known user id → the user's full name (falls back to email if
   *    the name is blank).
   *  - Unknown id (deactivated user not in the roster, or roster still
   *    loading) → the first 8 chars of the UUID so the row is at least
   *    scannable. */
  private resolveUserName(raw: unknown): string {
    if (raw == null) return 'Unassigned';
    if (typeof raw !== 'string' || raw.length === 0) return 'Unassigned';
    const hit = this.usersById().get(raw);
    if (hit) return hit.full_name?.trim() || hit.email || raw.slice(0, 8);
    return raw.slice(0, 8);
  }

  private toLocalDay(iso: string): string {
    // Convert to local-calendar YYYY-MM-DD so "Today" matches what the
    // user sees on their wall clock, not UTC.
    const d = new Date(iso);
    const year = d.getFullYear();
    const month = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  }

  private formatDayLabel(day: string): string {
    const today = this.toLocalDay(new Date().toISOString());
    if (day === today) return 'Today';
    const yest = new Date();
    yest.setDate(yest.getDate() - 1);
    if (day === this.toLocalDay(yest.toISOString())) return 'Yesterday';
    return new Date(`${day}T00:00:00`).toLocaleDateString(undefined, {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  }
}
