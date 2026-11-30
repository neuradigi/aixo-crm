import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed, fakeAsync, flushMicrotasks, tick } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { Observable, Subject, of, throwError } from 'rxjs';

import { ToastService } from '@shared/components/toast/toast.service';
import { FurnitureAuthService } from '../auth/auth.service';
import { StaffApiService } from '../staff/staff-api.service';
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
    const staffSpy = jasmine.createSpyObj<StaffApiService>('StaffApiService', ['list']);
    staffSpy.list.and.returnValue(of([]));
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
        { provide: StaffApiService, useValue: staffSpy },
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
});
