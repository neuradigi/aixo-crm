import { CommonModule, DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  HostListener,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';
import { Subscription } from 'rxjs';

import { extractApiError } from '@core/services/api-error.util';
import { ToastService } from '@shared/components/toast/toast.service';
import { FurnitureAuthService } from '../auth/auth.service';
import { StaffApiService, StaffListItem } from '../staff/staff-api.service';

import {
  UrlFilterStateConfig,
  UrlFilterStateDirective,
} from '../shared/directives/url-filter-state.directive';
import { PageHeaderComponent } from '../shared/page-header/page-header.component';

import { ChannelChipComponent } from './channel-chip.component';
import { TemplateStatusBadgeComponent } from './template-status-badge.component';
import {
  TemplateChannel,
  TemplateDisplayStatus,
  TemplateRead,
  TemplateSort,
  TemplateSyncResult,
  TemplatesApiService,
} from './templates-api.service';

/**
 * Templates library — AiSensy-style (templates-page-refresh).
 *
 * Status tabs filter on the server-side merged `display_status`; channel
 * chips under them carry counts for the active tab + search. Tab, chip,
 * search, sort and page live in the URL. Sync Status runs the full Meta
 * sync for the org. Pagination is server-side (`limit` / `offset`).
 */

const PAGE_SIZE = 25;
// External-status auto-refresh: silently re-fetch the list + counts every
// 15s while any visible row is still awaiting Meta review (`pending` /
// `paused`). An idle page issues zero requests. The webhook, the 2-min
// sweep and the hourly refresh update the DB; this poll shows it.
const EXTERNAL_STATUS_POLL_MS = 15_000;

type TemplateTab =
  | 'all'
  | 'draft'
  | 'in_review'
  | 'pending'
  | 'approved'
  | 'rejected'
  | 'paused'
  | 'archived';

interface StatusTab {
  id: TemplateTab;
  label: string;
  icon: string;
  statuses: TemplateDisplayStatus[];
}

/** Status tabs, left to right. Draft also holds published WhatsApp
 *  templates never sent to Meta ("not yet with Meta", as AiSensy). */
const STATUS_TABS: readonly StatusTab[] = [
  {
    id: 'all',
    label: 'All',
    icon: 'list',
    statuses: ['draft', 'in_review', 'not_submitted', 'pending', 'approved', 'rejected', 'paused'],
  },
  { id: 'draft', label: 'Draft', icon: 'pencil', statuses: ['draft', 'not_submitted'] },
  { id: 'in_review', label: 'In review', icon: 'eye', statuses: ['in_review'] },
  { id: 'pending', label: 'Pending', icon: 'clock', statuses: ['pending'] },
  { id: 'approved', label: 'Approved', icon: 'check-circle-2', statuses: ['approved'] },
  { id: 'rejected', label: 'Rejected', icon: 'x-circle', statuses: ['rejected'] },
  { id: 'paused', label: 'Paused', icon: 'pause-circle', statuses: ['paused'] },
  { id: 'archived', label: 'Archived', icon: 'archive', statuses: ['archived'] },
];

interface ChannelChip {
  value: TemplateChannel;
  label: string;
  /** Shown only while its count is above zero or it's the selected chip. */
  onlyWhenUsed: boolean;
}

const CHANNEL_CHIPS: readonly ChannelChip[] = [
  { value: 'whatsapp', label: 'WhatsApp', onlyWhenUsed: false },
  { value: 'email', label: 'Email', onlyWhenUsed: false },
  { value: 'sms', label: 'SMS', onlyWhenUsed: false },
  { value: 'push', label: 'Push', onlyWhenUsed: false },
  { value: 'facebook', label: 'Messenger', onlyWhenUsed: true },
  { value: 'instagram', label: 'Instagram', onlyWhenUsed: true },
];

const DEFAULT_SORT: TemplateSort = 'created';
const SORTS: readonly TemplateSort[] = ['created', 'name', 'updated'];

@Component({
  selector: 'app-templates-page',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    CommonModule,
    RouterLink,
    DatePipe,
    LucideAngularModule,
    ChannelChipComponent,
    PageHeaderComponent,
    TemplateStatusBadgeComponent,
    UrlFilterStateDirective,
  ],
  templateUrl: './templates.page.html',
})
export class TemplatesPageComponent {
  private readonly api = inject(TemplatesApiService);
  private readonly auth = inject(FurnitureAuthService);
  private readonly staffApi = inject(StaffApiService);
  private readonly toast = inject(ToastService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly router = inject(Router);

  protected readonly STATUS_TABS = STATUS_TABS;
  protected readonly PAGE_SIZE = PAGE_SIZE;

  /** Attribution track — staff hydration for the "Created by" / "Approved
   *  by" columns. Loaded once at page mount; missing ids show `—`. */
  protected readonly staffById = signal<Map<string, StaffListItem>>(new Map());

  protected staffName(userId: string | null): string {
    if (!userId) return '—';
    return this.staffById().get(userId)?.full_name ?? '—';
  }

  // List + paging state.
  protected readonly items = signal<TemplateRead[]>([]);
  protected readonly total = signal<number>(0);
  protected readonly loading = signal<boolean>(false);
  protected readonly loadError = signal<string | null>(null);
  protected readonly pageIndex = signal<number>(0);

  // View state — every piece round-trips through the URL (`urlState`).
  protected readonly tab = signal<TemplateTab>('all');
  protected readonly channel = signal<TemplateChannel | ''>('');
  protected readonly searchQuery = signal<string>('');
  /** Debounced `searchQuery` — what actually drives the API. */
  protected readonly debouncedSearch = signal<string>('');
  protected readonly sort = signal<TemplateSort>(DEFAULT_SORT);

  /** Per-channel counts for the active tab + search (null until loaded). */
  protected readonly channelCounts = signal<Record<string, number> | null>(null);
  protected readonly channelCountTotal = computed(() =>
    Object.values(this.channelCounts() ?? {}).reduce((a, b) => a + b, 0),
  );
  protected readonly visibleChips = computed(() => {
    const counts = this.channelCounts() ?? {};
    return CHANNEL_CHIPS.filter(
      (chip) =>
        !chip.onlyWhenUsed || (counts[chip.value] ?? 0) > 0 || this.channel() === chip.value,
    );
  });
  /** The org's non-archived WhatsApp templates, unfiltered — decides
   *  whether Sync Status is offered at all (null until loaded). */
  protected readonly whatsappTotal = signal<number | null>(null);

  protected readonly urlState: UrlFilterStateConfig = {
    tab: {
      queryKey: 'tab',
      defaultValue: 'all',
      read: () => this.tab(),
      write: (v) => this.tab.set(STATUS_TABS.some((t) => t.id === v) ? (v as TemplateTab) : 'all'),
    },
    channel: {
      queryKey: 'channel',
      defaultValue: '',
      read: () => this.channel(),
      write: (v) =>
        this.channel.set(CHANNEL_CHIPS.some((c) => c.value === v) ? (v as TemplateChannel) : ''),
    },
    q: {
      queryKey: 'q',
      defaultValue: '',
      read: () => this.debouncedSearch(),
      write: (v) => {
        this.searchQuery.set(v);
        this.debouncedSearch.set(v.trim());
      },
    },
    sort: {
      queryKey: 'sort',
      defaultValue: DEFAULT_SORT,
      read: () => this.sort(),
      write: (v) =>
        this.sort.set(SORTS.includes(v as TemplateSort) ? (v as TemplateSort) : DEFAULT_SORT),
    },
    page: {
      queryKey: 'page',
      defaultValue: '1',
      read: () => String(this.pageIndex() + 1),
      write: (v) => this.pageIndex.set(Math.max(0, (Number.parseInt(v, 10) || 1) - 1)),
    },
  };

  // --- row actions ------------------------------------------------------
  protected readonly menuOpenFor = signal<string | null>(null);
  protected readonly confirmArchiveFor = signal<TemplateRead | null>(null);
  protected readonly rowBusy = signal<string | null>(null);
  protected readonly actionError = signal<string | null>(null);

  protected readonly canWrite = computed(() => this.auth.hasPermission('templates.write'));
  /** Reviewers see a "Needs approval" chip on rows in `in_review`. */
  protected readonly canReview = computed(() => this.auth.hasPermission('templates.review'));
  protected readonly canSync = computed(
    () => this.auth.hasPermission('templates.submit_external') && (this.whatsappTotal() ?? 0) > 0,
  );
  protected readonly syncing = signal(false);

  protected readonly totalPages = computed(() => Math.max(1, Math.ceil(this.total() / PAGE_SIZE)));
  protected readonly hasPrev = computed(() => this.pageIndex() > 0);
  protected readonly hasNext = computed(() => this.pageIndex() < this.totalPages() - 1);

  /** Any narrowing beyond the default All tab — drives the empty-state copy. */
  protected readonly isFiltered = computed(
    () => this.tab() !== 'all' || this.channel() !== '' || this.debouncedSearch().length > 0,
  );

  private searchTimer: ReturnType<typeof setTimeout> | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  /** In-flight list / counts requests. A newer request cancels the older
   *  one so a slow response for old filters can never overwrite fresher
   *  rows or counts. */
  private listSub: Subscription | null = null;
  private countsSub: Subscription | null = null;
  /** True while a user-triggered (non-silent) load is running — the
   *  background poll skips its tick instead of cancelling that load. */
  private foregroundLoading = false;

  /** True when at least one visible row is awaiting Meta review. */
  protected readonly hasInFlightExternal = computed(() =>
    this.items().some((r) => r.external_status === 'pending' || r.external_status === 'paused'),
  );

  constructor() {
    // List: re-fetch whenever the view changes.
    effect(() => {
      void this.tab();
      void this.channel();
      void this.debouncedSearch();
      void this.sort();
      void this.pageIndex();
      this.reload();
    });
    // Chip counts follow the tab + search, not the selected chip.
    effect(() => {
      void this.tab();
      void this.debouncedSearch();
      this.loadCounts();
    });
    this.loadWhatsappTotal();

    this.staffApi
      .list()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (rows) => {
          const map = new Map<string, StaffListItem>();
          for (const r of rows) map.set(r.id, r);
          this.staffById.set(map);
        },
        // Silent — the attribution cells show `—`.
        error: () => undefined,
      });

    effect(() => {
      if (this.hasInFlightExternal()) {
        this.startExternalStatusPoll();
      } else {
        this.stopExternalStatusPoll();
      }
    });

    this.destroyRef.onDestroy(() => {
      this.stopExternalStatusPoll();
      if (this.searchTimer) clearTimeout(this.searchTimer);
    });
  }

  // --- tabs / chips / search ---------------------------------------------

  protected selectTab(tab: TemplateTab): void {
    if (this.tab() === tab) return;
    this.tab.set(tab);
    this.pageIndex.set(0);
  }

  /** Arrow / Home / End move between tabs (WAI-ARIA tablist). */
  protected onTabKeydown(event: KeyboardEvent): void {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    const ids = STATUS_TABS.map((t) => t.id);
    const cur = ids.indexOf(this.tab());
    let next = cur;
    if (event.key === 'ArrowRight') next = (cur + 1) % ids.length;
    else if (event.key === 'ArrowLeft') next = (cur - 1 + ids.length) % ids.length;
    else if (event.key === 'Home') next = 0;
    else next = ids.length - 1;
    this.selectTab(ids[next]);
    document.getElementById(`templates-tab-${ids[next]}`)?.focus();
  }

  protected selectChannel(channel: TemplateChannel | ''): void {
    if (this.channel() === channel) return;
    this.channel.set(channel);
    this.pageIndex.set(0);
  }

  protected chipCount(channel: TemplateChannel): number {
    return this.channelCounts()?.[channel] ?? 0;
  }

  protected onSearchInput(value: string): void {
    this.searchQuery.set(value);
    if (this.searchTimer) clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => {
      this.debouncedSearch.set(value.trim());
      this.pageIndex.set(0);
    }, 300);
  }

  // --- Sync Status ---------------------------------------------------------

  protected runSync(): void {
    if (this.syncing()) return;
    this.syncing.set(true);
    this.api
      .syncAll()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.syncing.set(false);
          this.toast.success('Synced with Meta', { subtitle: syncSummary(result) });
          this.refreshAll();
        },
        error: (err: HttpErrorResponse) => {
          this.syncing.set(false);
          this.toast.error(syncErrorMessage(err));
        },
      });
  }

  // --- row navigation + actions -----------------------------------------

  /** Whole-row click opens the editor (links / buttons inside the row
   *  handle their own clicks). */
  protected openRow(row: TemplateRead, event: MouseEvent): void {
    if ((event.target as HTMLElement).closest('a, button')) return;
    void this.router.navigate(['/user/templates', row.id]);
  }

  protected toggleMenu(id: string, event: Event): void {
    event.stopPropagation();
    this.menuOpenFor.update((cur) => (cur === id ? null : id));
  }

  @HostListener('document:click')
  protected closeMenu(): void {
    this.menuOpenFor.set(null);
  }

  @HostListener('document:keydown.escape')
  protected onEscape(): void {
    this.menuOpenFor.set(null);
    this.confirmArchiveFor.set(null);
  }

  protected duplicate(row: TemplateRead): void {
    this.menuOpenFor.set(null);
    if (this.rowBusy()) return;
    this.rowBusy.set(row.id);
    this.actionError.set(null);
    this.api
      .duplicate(row.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (copy) => {
          this.rowBusy.set(null);
          void this.router.navigate(['/user/templates', copy.id]);
        },
        error: (err: HttpErrorResponse) => {
          this.rowBusy.set(null);
          this.actionError.set(extractApiError(err) ?? 'Could not duplicate the template.');
        },
      });
  }

  protected askArchive(row: TemplateRead): void {
    this.menuOpenFor.set(null);
    this.confirmArchiveFor.set(row);
  }

  protected confirmArchive(): void {
    const row = this.confirmArchiveFor();
    if (!row || this.rowBusy()) return;
    this.rowBusy.set(row.id);
    this.actionError.set(null);
    this.api
      .archiveViaWorkflow(row.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.rowBusy.set(null);
          this.confirmArchiveFor.set(null);
          this.refreshAll();
        },
        error: (err: HttpErrorResponse) => {
          this.rowBusy.set(null);
          this.confirmArchiveFor.set(null);
          this.actionError.set(extractApiError(err) ?? 'Could not archive the template.');
        },
      });
  }

  // --- pagination -----------------------------------------------------

  protected nextPage(): void {
    if (this.hasNext()) this.pageIndex.update((p) => p + 1);
  }

  protected prevPage(): void {
    if (this.hasPrev()) this.pageIndex.update((p) => p - 1);
  }

  // --- fetch ----------------------------------------------------------

  /** List, chip counts and the Sync-visibility total — after anything
   *  that moves templates between tabs (sync, archive). */
  private refreshAll(): void {
    this.reload();
    this.loadCounts();
    this.loadWhatsappTotal();
  }

  private reload(): void {
    this.loading.set(true);
    this.loadError.set(null);
    this.fetchPage({ silent: false });
  }

  private activeStatuses(): TemplateDisplayStatus[] {
    return STATUS_TABS.find((t) => t.id === this.tab())?.statuses ?? STATUS_TABS[0].statuses;
  }

  private fetchPage({ silent }: { silent: boolean }): void {
    if (silent && this.foregroundLoading) return;
    this.foregroundLoading = !silent;
    this.listSub?.unsubscribe();
    const channel = this.channel();
    this.listSub = this.api
      .list({
        channel: channel || undefined,
        display_status: this.activeStatuses(),
        q: this.debouncedSearch() || undefined,
        sort: this.sort(),
        limit: PAGE_SIZE,
        offset: this.pageIndex() * PAGE_SIZE,
      })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (res) => {
          this.foregroundLoading = false;
          // The list shrank under us (archive, sync, a poll) — step back
          // to the last page that still has rows; the effect refetches.
          const lastPage = Math.max(0, Math.ceil(res.total / PAGE_SIZE) - 1);
          if (this.pageIndex() > lastPage) {
            this.pageIndex.set(lastPage);
            return;
          }
          this.items.set(res.items);
          this.total.set(res.total);
          if (!silent) this.loading.set(false);
        },
        error: (err: HttpErrorResponse) => {
          if (silent) return;
          this.foregroundLoading = false;
          this.items.set([]);
          this.total.set(0);
          this.loading.set(false);
          this.loadError.set(extractApiError(err) ?? 'Could not load templates.');
        },
      });
  }

  private loadCounts(): void {
    this.countsSub?.unsubscribe();
    this.countsSub = this.api
      .counts({
        display_status: this.activeStatuses(),
        q: this.debouncedSearch() || undefined,
      })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (c) => this.channelCounts.set(c),
        // Chip counts are decoration — keep the previous numbers.
        error: () => undefined,
      });
  }

  private loadWhatsappTotal(): void {
    this.api
      .counts()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (c) => this.whatsappTotal.set(c['whatsapp'] ?? 0),
        error: () => undefined,
      });
  }

  private startExternalStatusPoll(): void {
    if (this.pollTimer !== null) return;
    this.pollTimer = setInterval(() => {
      this.fetchPage({ silent: true });
      this.loadCounts();
    }, EXTERNAL_STATUS_POLL_MS);
  }

  private stopExternalStatusPoll(): void {
    if (this.pollTimer === null) return;
    clearInterval(this.pollTimer);
    this.pollTimer = null;
  }

  // Trackby helper for the template's @for loop.
  protected trackById = (_: number, row: TemplateRead) => row.id;
}

/** Toast subtitle for a finished sync, e.g. "12 checked · 2 status
 *  changes · 1 Health update · 1 imported". */
function syncSummary(result: TemplateSyncResult): string {
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const parts = [plural(result.checked, 'template checked', 'templates checked')];
  if (result.status_changed) {
    parts.push(plural(result.status_changed, 'status change', 'status changes'));
  }
  if (result.quality_changed) {
    parts.push(plural(result.quality_changed, 'Health update', 'Health updates'));
  }
  if (result.imported) parts.push(`${result.imported} imported`);
  if (result.cleared) parts.push(`${result.cleared} removed at Meta`);
  return parts.join(' · ');
}

/** 429 → how long to wait; anything else → the server's message. */
function syncErrorMessage(err: HttpErrorResponse): string {
  const detail = (err.error as { detail?: { code?: string; retry_after_seconds?: number } })
    ?.detail;
  if (err.status === 429 && detail) {
    const wait = detail.retry_after_seconds ?? 5;
    return detail.code === 'sync_running'
      ? `A sync is already running — try again in ${wait}s.`
      : `Synced moments ago — try again in ${wait}s.`;
  }
  return extractApiError(err) ?? 'Could not sync with Meta.';
}
