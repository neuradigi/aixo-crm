/**
 * Step 8 — Failed lead imports (DLQ) table (inline expandable).
 *
 * Loaded on first visibility (parent toggles `visible` input).
 * Columns:
 *   - Lead (name / contact parsed server-side, source + form name)
 *   - Reason (plain-language, server-side)
 *   - When (relative)
 *   - Retry / Dismiss buttons + a Details toggle that expands the raw
 *     error, retry count, ids and payload for support
 *
 * Replay POSTs to `/dlq/{id}/replay` — row stays in the list with
 * `replayed_at` stamped + `replayed_by=<actor>`. Discard POSTs to
 * `/dlq/{id}/discard` — row stays with `replayed_at` stamped +
 * `replayed_by=NULL` (the discriminator).
 *
 * After either action: refetch the page so the row's "Replayed" /
 * "Discarded" pill renders correctly. The status panel above also
 * refreshes via its 30s poll.
 *
 * Pagination: server-side, size=20, simple prev/next. No bulk select
 * in v1 — spec excludes bulk replay.
 */
import { DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';

import { extractApiError } from '@core/services/api-error.util';
import { ConfirmDialogService } from '../../shared/confirm-dialog/confirm-dialog.service';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../shared/forms/mobile-select.component';
import {
  IntegrationDLQRow,
  IntegrationProvider,
  IntegrationsApiService,
  IntegrationSubscription,
} from './integrations-api.service';

const PAGE_SIZE = 20;

const SOURCE_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: '', label: 'All' },
  { value: 'google_ads', label: 'Google Ads' },
  { value: 'meta_ads', label: 'Meta Ads' },
];

@Component({
  selector: 'app-dlq-list',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DatePipe, LucideAngularModule, MobileSelectComponent],
  templateUrl: './dlq-list.component.html',
})
export class DlqListComponent {
  /** Parent toggles to true when the status banner is clicked. The
   *  effect below triggers the first fetch on the transition. */
  readonly visible = input<boolean>(false);

  /** The page's already-loaded form subscriptions — used to show each
   *  failed lead's form by name instead of by id. */
  readonly subscriptions = input<IntegrationSubscription[]>([]);

  /** Emitted after replay/discard so the parent can also refresh
   *  the status panel + integrations list (open DLQ count drops). */
  readonly changed = output<void>();

  private readonly api = inject(IntegrationsApiService);
  private readonly confirmDialog = inject(ConfirmDialogService);
  private readonly destroyRef = inject(DestroyRef);

  protected readonly rows = signal<IntegrationDLQRow[]>([]);
  protected readonly total = signal(0);
  protected readonly page = signal(1);
  protected readonly providerFilter = signal<IntegrationProvider | ''>('');
  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);
  /** dlq-id of an in-flight Replay/Discard so we can disable both
   *  buttons on that row while the request resolves. */
  protected readonly actionInFlight = signal<string | null>(null);
  protected readonly sourceOptions = SOURCE_OPTIONS;
  /** dlq-id whose Details row is expanded — one at a time. */
  protected readonly expandedId = signal<string | null>(null);

  /** `integration_id:external_form_id` → form name. */
  private readonly formLabels = computed(
    () =>
      new Map(
        this.subscriptions().map((s) => [
          `${s.integration_id}:${s.external_form_id}`,
          s.external_form_label,
        ]),
      ),
  );

  protected readonly totalPages = computed(() => Math.max(1, Math.ceil(this.total() / PAGE_SIZE)));

  constructor() {
    // Lazy load: only fetch when the panel is visible. Refetch on
    // page / filter change.
    effect(() => {
      if (!this.visible()) return;
      // Reading these signals registers the effect dependency.
      this.page();
      this.providerFilter();
      this._fetch();
    });
  }

  // --- handlers ----------------------------------------------------

  setProvider(p: IntegrationProvider | ''): void {
    if (this.providerFilter() === p) return;
    this.providerFilter.set(p);
    this.page.set(1);
  }

  prevPage(): void {
    if (this.page() <= 1) return;
    this.page.update((p) => p - 1);
  }

  nextPage(): void {
    if (this.page() >= this.totalPages()) return;
    this.page.update((p) => p + 1);
  }

  replay(row: IntegrationDLQRow): void {
    if (this.actionInFlight()) return;
    if (row.replayed_at !== null) return;
    this.actionInFlight.set(row.id);
    this.error.set(null);
    this.api
      .replayDlq(row.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.actionInFlight.set(null);
          this._fetch();
          this.changed.emit();
        },
        error: (err: HttpErrorResponse) => {
          this.actionInFlight.set(null);
          this.error.set(extractApiError(err));
        },
      });
  }

  async discard(row: IntegrationDLQRow): Promise<void> {
    if (this.actionInFlight()) return;
    if (row.replayed_at !== null) return;
    const ok = await this.confirmDialog.ask({
      title: 'Dismiss this failed lead?',
      body: 'It won’t be imported and will stop counting as a failure. It stays in this list as Dismissed for your records.',
      confirmLabel: 'Dismiss',
      cancelLabel: 'Keep',
      danger: true,
    });
    if (!ok) return;
    this.actionInFlight.set(row.id);
    this.error.set(null);
    this.api
      .discardDlq(row.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.actionInFlight.set(null);
          this._fetch();
          this.changed.emit();
        },
        error: (err: HttpErrorResponse) => {
          this.actionInFlight.set(null);
          this.error.set(extractApiError(err));
        },
      });
  }

  // --- view helpers ------------------------------------------------

  /** Discriminator: replayed_at + replayed_by → real replay;
   *  replayed_at + replayed_by=null → discard; both null → open. */
  protected rowStatus(row: IntegrationDLQRow): 'open' | 'replayed' | 'discarded' {
    if (row.replayed_at === null) return 'open';
    if (row.replayed_by === null) return 'discarded';
    return 'replayed';
  }

  toggleDetails(id: string): void {
    this.expandedId.update((current) => (current === id ? null : id));
  }

  protected providerLabel(row: IntegrationDLQRow): string {
    return row.provider === 'google_ads' ? 'Google Ads' : 'Meta Ads';
  }

  /** Best identity the payload offers; Meta rows carry ids only. */
  protected leadTitle(row: IntegrationDLQRow): string {
    const { name, email, phone } = row.lead;
    return name ?? email ?? phone ?? `${this.providerLabel(row)} lead`;
  }

  /** Contact details not already used as the title. Meta rows have
   *  none, so say where they come from instead of leaving a gap. */
  protected leadContact(row: IntegrationDLQRow): string | null {
    const { name, email, phone } = row.lead;
    const title = this.leadTitle(row);
    const parts = [email, phone].filter((v): v is string => !!v && v !== title);
    if (parts.length > 0) return parts.join(' · ');
    if (!name && !email && !phone && row.provider === 'meta_ads') {
      return 'Contact details are fetched from Meta when the lead imports';
    }
    return null;
  }

  protected formLabel(row: IntegrationDLQRow): string | null {
    const formId = row.lead.external_form_id;
    if (!formId) return null;
    return this.formLabels().get(`${row.integration_id}:${formId}`) ?? `Form ${formId}`;
  }

  protected prettyPayload(row: IntegrationDLQRow): string {
    return JSON.stringify(row.payload ?? {}, null, 2);
  }

  protected formatRelative(iso: string): string {
    const seconds = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
    if (seconds < 60) return `${seconds}s ago`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    return `${days}d ago`;
  }

  // --- internals ---------------------------------------------------

  private _fetch(): void {
    this.loading.set(true);
    this.error.set(null);
    const filters = {
      page: this.page(),
      size: PAGE_SIZE,
      ...(this.providerFilter() ? { provider: this.providerFilter() as IntegrationProvider } : {}),
    };
    this.api
      .listDlq(filters)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (res) => {
          this.rows.set(res.items);
          this.total.set(res.total);
          this.loading.set(false);
        },
        error: (err: HttpErrorResponse) => {
          this.loading.set(false);
          this.error.set(extractApiError(err));
        },
      });
  }
}
