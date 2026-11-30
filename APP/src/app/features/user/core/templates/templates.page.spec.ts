import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed, fakeAsync, flushMicrotasks, tick } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { Observable, Subject, of, throwError } from 'rxjs';

import { ToastService } from '@shared/components/toast/toast.service';
import { ConfirmDialogService } from '../shared/confirm-dialog/confirm-dialog.service';
import { FurnitureAuthService } from '../auth/auth.service';
import { TemplatesPageComponent } from './templates.page';
import {
  TemplateCountsQuery,
  TemplateListQuery,
  TemplateListResponse,
  TemplateRead,
  TemplatesApiService,
  TemplateSyncResult,
} from './templates-api.service';

describe('TemplatesPageComponent', () => {
  let apiSpy: jasmine.SpyObj<TemplatesApiService>;
  let toastSpy: jasmine.SpyObj<ToastService>;
  let confirmAsk: jasmine.Spy;
  let permissions: Set<string>;
  let whatsappTotal: number;
  let tabCounts: (query: TemplateCountsQuery) => Observable<Record<string, number>>;

  const EMPTY: TemplateListResponse = { items: [], total: 0, limit: 25, offset: 0 };

  function makeFixture(
    queryParams: Record<string, string> = {},
  ): ComponentFixture<TemplatesPageComponent> {
    apiSpy = jasmine.createSpyObj<TemplatesApiService>('TemplatesApiService', [
      'list',
      'counts',
      'syncAll',
      'duplicate',
      'archiveViaWorkflow',
    ]);
    apiSpy.list.and.returnValue(of(EMPTY));
    apiSpy.counts.and.callFake((query?: TemplateCountsQuery) =>
      query?.display_status ? tabCounts(query) : of({ whatsapp: whatsappTotal }),
    );
    toastSpy = jasmine.createSpyObj<ToastService>('ToastService', ['success', 'error', 'info']);
    confirmAsk = jasmine.createSpy('ask').and.resolveTo(true);
    const params = convertToParamMap(queryParams);

    TestBed.configureTestingModule({
      imports: [TemplatesPageComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: ActivatedRoute,
          useValue: { queryParamMap: of(params), snapshot: { queryParamMap: params } },
        },
        { provide: TemplatesApiService, useValue: apiSpy },
        { provide: ToastService, useValue: toastSpy },
        { provide: ConfirmDialogService, useValue: { ask: confirmAsk } },
        {
          provide: FurnitureAuthService,
          useValue: { hasPermission: (k: string) => permissions.has(k) },
        },
      ],
    });

    const fixture = TestBed.createComponent(TemplatesPageComponent);
    fixture.detectChanges();
    return fixture;
  }

  function lastListQuery(): TemplateListQuery {
    return apiSpy.list.calls.mostRecent().args[0] ?? {};
  }

  function button(
    fixture: ComponentFixture<TemplatesPageComponent>,
    text: string,
  ): HTMLButtonElement {
    const found = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('button'),
    ).find((b) => b.textContent?.trim().startsWith(text));
    if (!found) throw new Error(`no button "${text}"`);
    return found;
  }

  beforeEach(() => {
    permissions = new Set(['templates.read', 'templates.write', 'templates.submit_external']);
    whatsappTotal = 3;
    tabCounts = () => of({ whatsapp: 2, email: 1 });
  });

  it('renders the empty state when there are no templates', () => {
    const fixture = makeFixture();
    expect(fixture.nativeElement.textContent).toContain('No templates yet');
  });

  it('the Draft tab asks for draft and not-yet-submitted templates', () => {
    const fixture = makeFixture();
    button(fixture, 'Draft').click();
    fixture.detectChanges();
    expect(lastListQuery().display_status).toEqual(['draft', 'not_submitted']);
    expect(lastListQuery().offset).toBe(0);
  });

  it('a channel chip filters the list and shows its count', () => {
    const fixture = makeFixture();
    const chip = button(fixture, 'WhatsApp');
    expect(chip.textContent).toContain('2');
    chip.click();
    fixture.detectChanges();
    expect(lastListQuery().channel).toBe('whatsapp');
  });

  it('search waits for typing to pause, then refreshes list and counts', fakeAsync(() => {
    const fixture = makeFixture();
    const countsBefore = apiSpy.counts.calls.count();
    const input = fixture.nativeElement.querySelector('#templates_q') as HTMLInputElement;
    input.value = 'promo';
    input.dispatchEvent(new Event('input'));
    tick(299);
    expect(lastListQuery().q).toBeUndefined();
    tick(1);
    fixture.detectChanges();
    expect(lastListQuery().q).toBe('promo');
    expect(apiSpy.counts.calls.count()).toBeGreaterThan(countsBefore);
  }));

  it('drops a slower, older counts response', () => {
    const responses: Subject<Record<string, number>>[] = [];
    tabCounts = () => {
      const subject = new Subject<Record<string, number>>();
      responses.push(subject);
      return subject;
    };
    const fixture = makeFixture();
    button(fixture, 'Approved').click();
    fixture.detectChanges();

    const [older, newer] = responses.slice(-2);
    newer.next({ whatsapp: 7 });
    older.next({ whatsapp: 99 });
    fixture.detectChanges();
    expect(button(fixture, 'WhatsApp').textContent).toContain('7');
  });

  it('opens the view the URL names', fakeAsync(() => {
    const fixture = makeFixture({ tab: 'rejected', channel: 'whatsapp' });
    flushMicrotasks();
    fixture.detectChanges();
    expect(lastListQuery().display_status).toEqual(['rejected']);
    expect(lastListQuery().channel).toBe('whatsapp');
  }));

  it('Sync Status spins, toasts the result and reloads', () => {
    const result = new Subject<TemplateSyncResult>();
    const fixture = makeFixture();
    apiSpy.syncAll.and.returnValue(result);
    const listCalls = apiSpy.list.calls.count();

    button(fixture, 'Sync Status').click();
    fixture.detectChanges();
    expect(button(fixture, 'Syncing').disabled).toBeTrue();

    result.next({ checked: 5, status_changed: 1, quality_changed: 2, imported: 0, cleared: 0 });
    result.complete();
    fixture.detectChanges();
    expect(toastSpy.success).toHaveBeenCalledWith('Synced with Meta', {
      subtitle: '5 templates checked · 1 status change · 2 Health updates',
    });
    expect(apiSpy.list.calls.count()).toBeGreaterThan(listCalls);
  });

  it('a throttled sync says how long to wait', () => {
    const fixture = makeFixture();
    apiSpy.syncAll.and.returnValue(
      throwError(
        () =>
          new HttpErrorResponse({
            status: 429,
            error: { detail: { code: 'sync_cooldown', retry_after_seconds: 12 } },
          }),
      ),
    );
    button(fixture, 'Sync Status').click();
    expect(toastSpy.error).toHaveBeenCalledWith('Synced moments ago — try again in 12s.');
  });

  it('hides Sync Status without the permission or without WhatsApp templates', () => {
    permissions.delete('templates.submit_external');
    let fixture = makeFixture();
    expect(fixture.nativeElement.textContent).not.toContain('Sync Status');

    TestBed.resetTestingModule();
    permissions.add('templates.submit_external');
    whatsappTotal = 0;
    fixture = makeFixture();
    expect(fixture.nativeElement.textContent).not.toContain('Sync Status');
  });

  it('arrow keys move between status tabs', () => {
    const fixture = makeFixture();
    const allTab = fixture.nativeElement.querySelector('#templates-tab-all') as HTMLButtonElement;
    allTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
    fixture.detectChanges();
    expect(lastListQuery().display_status).toEqual(['draft', 'not_submitted']);
    const draftTab = fixture.nativeElement.querySelector(
      '#templates-tab-draft',
    ) as HTMLButtonElement;
    expect(draftTab.getAttribute('aria-selected')).toBe('true');
  });

  it('next page asks for the second page', () => {
    const rows = Array.from({ length: 25 }, (_, i) => ({ id: `t${i}` }) as unknown as TemplateRead);
    const fixture = makeFixture();
    apiSpy.list.and.returnValue(of({ items: rows, total: 50, limit: 25, offset: 0 }));
    button(fixture, 'Draft').click();
    fixture.detectChanges();
    button(fixture, 'Next').click();
    fixture.detectChanges();
    expect(lastListQuery().offset).toBe(25);
  });
  // --- rows (Step 10) ---------------------------------------------------

  function row(overrides: Partial<TemplateRead>): TemplateRead {
    return {
      id: overrides.name ?? 'id',
      name: 'promo',
      channel: 'email',
      category: 'marketing',
      display_status: 'draft',
      internal_status: 'draft',
      external_status: 'n_a',
      external_rejection_reason: null,
      is_active: true,
      body_html: null,
      subject: null,
      whatsapp: null,
      created_at: '2026-11-28T10:00:00Z',
      ...overrides,
    } as TemplateRead;
  }

  function withRows(rows: TemplateRead[]): ComponentFixture<TemplatesPageComponent> {
    const fixture = makeFixture();
    apiSpy.list.and.returnValue(of({ items: rows, total: rows.length, limit: 25, offset: 0 }));
    button(fixture, 'Approved').click();
    fixture.detectChanges();
    return fixture;
  }

  function desktopRow(
    fixture: ComponentFixture<TemplatesPageComponent>,
    name: string,
  ): HTMLElement {
    const rows = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLElement>('tbody tr'),
    );
    const found = rows.find((r) => r.textContent?.includes(name));
    if (!found) throw new Error(`no row ${name}`);
    return found;
  }

  it('labels a live email template PUBLISHED and a Meta-approved one APPROVED', () => {
    const fixture = withRows([
      row({ name: 'mail', channel: 'email', display_status: 'approved' }),
      row({ name: 'wa', channel: 'whatsapp', display_status: 'approved' }),
    ]);
    expect(desktopRow(fixture, 'mail').textContent).toContain('Published');
    expect(desktopRow(fixture, 'wa').textContent).toContain('Approved');
  });

  it('shows Health only for live or paused WhatsApp templates', () => {
    const quality = { quality_score: 'GREEN', quality_updated_at: '2026-11-29T08:00:00Z' };
    const fixture = withRows([
      row({
        name: 'live',
        channel: 'whatsapp',
        display_status: 'approved',
        whatsapp: { ...quality } as TemplateRead['whatsapp'],
      }),
      row({
        name: 'resubmitted',
        channel: 'whatsapp',
        display_status: 'pending',
        whatsapp: { ...quality } as TemplateRead['whatsapp'],
      }),
      row({ name: 'mail', channel: 'email', display_status: 'approved' }),
    ]);
    expect(desktopRow(fixture, 'live').textContent).toContain('High');
    expect(desktopRow(fixture, 'resubmitted').textContent).not.toContain('High');
    expect(desktopRow(fixture, 'mail').textContent).not.toContain('High');
  });

  it('falls back for Category and Type when a WhatsApp row has no extension', () => {
    const fixture = withRows([
      row({
        name: 'bare',
        channel: 'whatsapp',
        category: 'transactional',
        display_status: 'approved',
      }),
      row({ name: 'html', channel: 'email', body_html: '<p>Hi</p>', display_status: 'approved' }),
    ]);
    const bare = desktopRow(fixture, 'bare').textContent ?? '';
    expect(bare).toContain('TRANSACTIONAL');
    expect(bare).toContain('TEXT');
    expect(desktopRow(fixture, 'html').textContent).toContain('HTML');
  });

  it('clicking the Name header sorts A–Z', () => {
    const fixture = withRows([row({ name: 'a', display_status: 'approved' })]);
    button(fixture, 'Name').click();
    fixture.detectChanges();
    expect(lastListQuery().sort).toBe('name');
  });

  it('archive asks through the confirm dialog, then reloads', async () => {
    const fixture = withRows([row({ name: 'old', display_status: 'approved' })]);
    apiSpy.archiveViaWorkflow.and.returnValue(of({} as TemplateRead));
    const listCalls = apiSpy.list.calls.count();

    const kebab = desktopRow(fixture, 'old').querySelector<HTMLButtonElement>(
      'button[aria-haspopup="menu"]',
    );
    kebab!.click();
    fixture.detectChanges();
    button(fixture, 'Archive').click();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(confirmAsk).toHaveBeenCalledWith(jasmine.objectContaining({ danger: true }));
    expect(apiSpy.archiveViaWorkflow).toHaveBeenCalled();
    expect(apiSpy.list.calls.count()).toBeGreaterThan(listCalls);
  });

  it('shows an empty state that fits the tab', () => {
    const fixture = makeFixture();
    button(fixture, 'Rejected').click();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('No rejected templates');
  });
});
