import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';

import { TemplatesApiService } from '../templates/templates-api.service';
import { FollowUpAutoSendPickerComponent } from './follow-up-auto-send-picker.component';
import { AutoSendSummary, LeadsApiService } from './leads-api.service';

/**
 * follow-up-auto-send Steps 8, 10, 11 + update-status-refresh Step 3 — the
 * Update Status auto-send picker: only usable templates are requested and
 * only those the server marks auto-send-ready are offered (the rest are
 * counted in a note), each row carries a category · language · opening
 * hint, an opted-out / address-less contact blocks the picker (judged on
 * the form's live phone / email), an existing scheduled message makes the
 * choice wait for Replace / Keep, an own send time travels with the
 * choice, and the preview shows the template filled with the lead's
 * details.
 */
describe('FollowUpAutoSendPickerComponent', () => {
  let fixture: ComponentFixture<FollowUpAutoSendPickerComponent>;
  let listCalls: unknown[];
  let pending: AutoSendSummary | null;
  let previewCalls: [string, string][];
  let items: Record<string, unknown>[];

  const template = {
    id: 't1',
    name: 'Following up',
    category: 'marketing',
    language: 'en',
    body_text: '\nHi {{contact.first_name}},\nthanks for visiting.',
    body_html: null,
    subject: null,
    auto_send_ready: true,
  };
  const needsValues = {
    ...template,
    id: 't2',
    name: 'Numbered',
    body_text: 'Hi {{1}}',
    auto_send_ready: false,
    auto_send_blocker: 'template_needs_values',
  };

  function setup(contact: Record<string, unknown>, channel: 'whatsapp' | 'email' = 'whatsapp') {
    listCalls = [];
    previewCalls = [];
    TestBed.configureTestingModule({
      imports: [FollowUpAutoSendPickerComponent],
      providers: [
        {
          provide: TemplatesApiService,
          useValue: {
            list: (q: unknown) => {
              listCalls.push(q);
              return of({ items, total: items.length, limit: 200, offset: 0 });
            },
          },
        },
        {
          provide: LeadsApiService,
          useValue: {
            getPendingAutoSend: () => of(pending),
            previewAutoSend: (leadId: string, templateId: string) => {
              previewCalls.push([leadId, templateId]);
              return of({
                channel: 'whatsapp',
                subject: null,
                body_text: 'Hi Asha',
                body_html: null,
                problem: null,
              });
            },
          },
        },
      ],
    });
    fixture = TestBed.createComponent(FollowUpAutoSendPickerComponent);
    fixture.componentRef.setInput('leadId', 'lead-1');
    fixture.componentRef.setInput('contact', contact);
    fixture.componentRef.setInput('channel', channel);
    fixture.componentRef.setInput('dueAt', '2030-01-01T10:30');
    fixture.detectChanges();
  }

  function pick(id: string): void {
    (fixture.componentInstance as unknown as { onPick(id: string): void }).onPick(id);
    fixture.detectChanges();
  }

  function options(): { value: string; label: string; description?: string }[] {
    return (
      fixture.componentInstance as unknown as {
        options(): { value: string; label: string; description?: string }[];
      }
    ).options();
  }

  function text(): string {
    return (fixture.nativeElement as HTMLElement).textContent ?? '';
  }

  beforeEach(() => {
    pending = null;
    items = [template];
  });

  it('offers only auto-send-ready templates, with a category · language · opening hint', () => {
    items = [template, needsValues, { ...template, id: 't3', auto_send_ready: undefined }];
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    expect(options().map((o) => o.value)).toEqual(['', 't1']);
    expect(options()[1].description).toBe('Marketing · en · Hi {{contact.first_name}},');
    expect(text()).toContain("2 templates hidden — they have fields auto-send can't fill in.");
  });

  it('says one template is hidden, and nothing when none are', () => {
    items = [template, needsValues];
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    expect(text()).toContain("1 template hidden — it has fields auto-send can't fill in.");
    TestBed.resetTestingModule();
    items = [template];
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    expect(text()).not.toContain('hidden');
  });

  it('explains when every template is hidden', () => {
    items = [needsValues];
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    expect(text()).toContain('None of your WhatsApp templates can be sent automatically');
    expect(fixture.nativeElement.querySelector('crm-mobile-select')).toBeNull();
  });

  it('offers "Add a phone number", or the contacts page when the contact is locked', () => {
    setup({ phone: null, whatsapp_opt_in_status: 'implicit' });
    const asked: string[] = [];
    fixture.componentInstance.addAddress.subscribe((field) => asked.push(field));
    const addButton = (): HTMLButtonElement | undefined =>
      Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('button')).find((b) =>
        b.textContent?.includes('Add a phone number'),
      );
    addButton()?.click();
    expect(asked).toEqual(['phone']);

    fixture.componentRef.setInput('addressLocked', true);
    fixture.detectChanges();
    expect(text()).toContain('Edit the contact on the contacts page');
    expect(addButton()).toBeUndefined();
  });

  it("judges the address on the form's live phone, not the saved contact", () => {
    setup({ phone: null, whatsapp_opt_in_status: 'implicit' });
    expect(text()).toContain('Add a phone number');
    fixture.componentRef.setInput('phone', '+919000000001');
    fixture.detectChanges();
    expect(text()).not.toContain('Add a phone number');
    pick('t1');
    expect(fixture.componentInstance.choice()?.templateId).toBe('t1');
    fixture.componentRef.setInput('phone', '');
    fixture.detectChanges();
    expect(fixture.componentInstance.choice()).toBeNull();
  });

  it('asks only for published, active, Meta-approved WhatsApp templates', () => {
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    expect(listCalls[0]).toEqual(
      jasmine.objectContaining({
        channel: 'whatsapp',
        internal_status: 'published',
        is_active: true,
        external_status: 'approved',
      }),
    );
  });

  it('emits the picked template with no decision needed', () => {
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    pick('t1');
    expect(fixture.componentInstance.choice()).toEqual({
      templateId: 't1',
      replace: false,
      sendAt: null,
      needsInput: false,
    });
  });

  it('sends an own time when one is picked, starting from the follow-up time', () => {
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    pick('t1');
    const picker = fixture.componentInstance as unknown as {
      onSendWhen(v: string): void;
      onCustomAt(v: string): void;
    };
    picker.onSendWhen('custom');
    expect(fixture.componentInstance.choice()?.sendAt).toBe(
      new Date('2030-01-01T10:30').toISOString(),
    );
    picker.onCustomAt('');
    expect(fixture.componentInstance.choice()?.needsInput).toBeTrue();
    picker.onCustomAt('2030-01-01T09:00');
    expect(fixture.componentInstance.choice()).toEqual({
      templateId: 't1',
      replace: false,
      sendAt: new Date('2030-01-01T09:00').toISOString(),
      needsInput: false,
    });
  });

  it("previews the template filled with this lead's details", () => {
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit', full_name: 'Asha' });
    pick('t1');
    expect(previewCalls).toEqual([['lead-1', 't1']]);
    const text = (fixture.nativeElement as HTMLElement).textContent ?? '';
    expect(text).toContain('Hi Asha');
    expect(text).not.toContain('{{contact.first_name}}');
  });

  it('blocks the picker for an opted-out contact', () => {
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'opted_out' });
    expect(fixture.nativeElement.textContent).toContain('opted out of WhatsApp');
    pick('t1');
    expect(fixture.componentInstance.choice()).toBeNull();
  });

  it('waits for Replace when the person already has a scheduled message', () => {
    pending = {
      id: 'a1',
      task_id: 'task',
      lead_id: 'lead-2',
      status: 'scheduled',
      channel: 'whatsapp',
      template_name: 'Older',
      due_at: '2030-01-01T05:00:00Z',
      reason: null,
      created_by_id: 'u',
    };
    setup({ phone: '+919000000001', whatsapp_opt_in_status: 'implicit' });
    pick('t1');
    expect(fixture.componentInstance.choice()?.needsInput).toBeTrue();
    (fixture.componentInstance as unknown as { replaceExisting(): void }).replaceExisting();
    expect(fixture.componentInstance.choice()).toEqual({
      templateId: 't1',
      replace: true,
      sendAt: null,
      needsInput: false,
    });
  });
});
