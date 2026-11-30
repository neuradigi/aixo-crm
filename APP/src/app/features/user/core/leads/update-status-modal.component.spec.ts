import { CUSTOM_ELEMENTS_SCHEMA } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';

import { FurnitureAuthService } from '../auth/auth.service';
import { Contact, ContactsApiService } from '../contacts/contacts-api.service';
import { PipelineStage } from '../pipelines/pipelines-api.service';
import { UsersDirectoryService } from '../shared/services/users-directory.service';
import {
  AutoSendChoice,
  FollowUpAutoSendPickerComponent,
} from './follow-up-auto-send-picker.component';
import { LeadFollowUpsPanelComponent } from './lead-follow-ups-panel.component';
import { Lead, LeadsApiService, LogUpdateRequest } from './leads-api.service';
import { UpdateStatusModalComponent } from './update-status-modal.component';

/**
 * update-status-refresh Step 4 — the Update Status form in three sections
 * (Status → Next follow-up → Contact), Assigned to under the follow-up,
 * Contact shown read-only until Edit (or an invalid field) opens it, "Save
 * update", and a Won / Lost stage that sets the auto-message aside without
 * losing it. The payload for an open lead is unchanged.
 */
describe('UpdateStatusModalComponent', () => {
  let fixture: ComponentFixture<UpdateStatusModalComponent>;
  let payloads: LogUpdateRequest[];

  const lead = {
    id: 'lead-1',
    contact_id: 'c1',
    pipeline_stage: 'new',
    source: 'widget',
    assigned_to_id: 'u1',
    lost_reason: null,
    lost_reason_other: null,
  } as unknown as Lead;
  const contact = {
    id: 'c1',
    full_name: 'Asha Rao',
    phone: '+919000000001',
    email: null,
    tags: ['vip'],
    anonymised_at: null,
  } as unknown as Contact;
  const stages = [
    { key: 'new', name: 'New', display_order: 1, is_won: false, is_lost: false },
    { key: 'won', name: 'Won', display_order: 2, is_won: true, is_lost: false },
  ] as unknown as PipelineStage[];
  const choice: AutoSendChoice = {
    templateId: 't1',
    replace: false,
    sendAt: null,
    needsInput: false,
  };

  interface Internals {
    form: UpdateStatusModalComponent['form'];
    autoSendChoice: { set(v: AutoSendChoice | null): void };
  }

  function internals(): Internals {
    return fixture.componentInstance as unknown as Internals;
  }

  function el(): HTMLElement {
    return fixture.nativeElement as HTMLElement;
  }

  beforeEach(() => {
    payloads = [];
    TestBed.configureTestingModule({
      imports: [UpdateStatusModalComponent],
      providers: [
        {
          provide: LeadsApiService,
          useValue: {
            logUpdate: (_id: string, payload: LogUpdateRequest) => {
              payloads.push(payload);
              return of({
                lead,
                next_follow_up_task_id: null,
                contact_tags: null,
                auto_send: null,
              });
            },
          },
        },
        { provide: UsersDirectoryService, useValue: { list: () => of([]) } },
        { provide: FurnitureAuthService, useValue: { hasPermission: () => true } },
        { provide: ContactsApiService, useValue: {} },
      ],
    });
    TestBed.overrideComponent(UpdateStatusModalComponent, {
      remove: { imports: [LeadFollowUpsPanelComponent, FollowUpAutoSendPickerComponent] },
      add: { schemas: [CUSTOM_ELEMENTS_SCHEMA] },
    });
    fixture = TestBed.createComponent(UpdateStatusModalComponent);
    fixture.componentRef.setInput('lead', lead);
    fixture.componentRef.setInput('contact', contact);
    fixture.componentRef.setInput('pipelineStages', stages);
    fixture.detectChanges();
  });

  function set(control: keyof Internals['form']['controls'], value: string): void {
    const ctrl = internals().form.controls[control];
    ctrl.setValue(value as never);
    ctrl.markAsDirty();
    fixture.detectChanges();
  }

  function submit(): void {
    (el().querySelector('button[type="submit"]') as HTMLButtonElement).click();
    fixture.detectChanges();
  }

  it('lays out Status, Next follow-up and Contact in that order', () => {
    const headings = Array.from(el().querySelectorAll('section')).map((s) =>
      s.querySelector('h3, [id$="-heading"]')?.textContent?.trim(),
    );
    expect(headings).toEqual(['Status', 'Next follow-up', 'Contact']);
    const followUp = el().querySelectorAll('section')[1];
    expect(followUp.textContent).toContain('Assigned to');
  });

  it('shows the contact read-only until Edit opens the fields', () => {
    const details = el().querySelector('dl') as HTMLElement;
    for (const value of ['Asha Rao', '+919000000001', 'Not added', 'Forms', 'vip']) {
      expect(details.textContent).toContain(value);
    }
    expect(el().querySelector('input[formcontrolname="contact_full_name"]')).toBeNull();

    const edit = el().querySelector('[aria-controls="us-contact-fields"]') as HTMLButtonElement;
    edit.click();
    fixture.detectChanges();
    expect(el().querySelector('dl')).toBeNull();
    expect(el().querySelector('input[formcontrolname="contact_full_name"]')).not.toBeNull();
  });

  it('opens Contact and shows the error when a contact field is invalid', () => {
    set('contact_phone', '12345');
    expect(el().querySelector('input[formcontrolname="contact_phone"]')).not.toBeNull();
    expect(el().querySelector('.field-error')).not.toBeNull();
  });

  it('saves with "Save update"', () => {
    const button = el().querySelector('button[type="submit"]') as HTMLButtonElement;
    expect(button.textContent?.trim()).toBe('Save update');
  });

  it('sends the same payload as before for an open lead', () => {
    set('remarks', 'Called, will visit Tuesday');
    submit();
    const dueAt = internals().form.controls.next_follow_up_at.value;
    expect(payloads).toEqual([
      {
        if_current_stage: 'new',
        remarks: 'Called, will visit Tuesday',
        next_follow_up: { due_at: new Date(dueAt).toISOString(), followup_type: 'call' },
      },
    ]);
  });

  it('sets the auto-message aside on a closed lead and brings it back when reopened', () => {
    set('next_follow_up_type', 'whatsapp');
    internals().autoSendChoice.set(choice);
    set('pipeline_stage', 'won');
    expect(el().textContent).toContain("Auto-messages can't be scheduled on a closed lead.");
    submit();
    expect(payloads[0].next_follow_up?.auto_send_template_id).toBeUndefined();

    set('pipeline_stage', 'new');
    expect(el().textContent).not.toContain('closed lead');
    submit();
    expect(payloads[1].next_follow_up?.auto_send_template_id).toBe('t1');
  });

  // --- Step 5: quick picks ---------------------------------------------------

  it('sets the follow-up type from its chip', () => {
    const chip = Array.from(el().querySelectorAll<HTMLButtonElement>('[role="radio"]')).find(
      (b) => b.textContent?.trim() === 'WhatsApp',
    ) as HTMLButtonElement;
    chip.click();
    fixture.detectChanges();
    expect(internals().form.controls.next_follow_up_type.value).toBe('whatsapp');
    expect(chip.getAttribute('aria-checked')).toBe('true');
  });

  it('offers the follow-up time quick picks', () => {
    const labels = Array.from(el().querySelectorAll('crm-mobile-datetime button.chip')).map((b) =>
      b.textContent?.trim(),
    );
    expect(labels).toEqual(['In 2 h', 'Tomorrow 10:00', 'In 3 days', 'Next week']);
  });

  it('opens Contact and focuses the phone field for "Add a phone number"', async () => {
    (
      fixture.componentInstance as unknown as { focusContactField(f: 'phone' | 'email'): void }
    ).focusContactField('phone');
    fixture.detectChanges();
    await fixture.whenStable();
    const phone = el().querySelector('input[formcontrolname="contact_phone"]');
    expect(phone).not.toBeNull();
    expect(document.activeElement).toBe(phone);
  });
});
