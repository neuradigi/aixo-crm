import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  HostListener,
  Input,
  Output,
  computed,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { FormBuilder, ReactiveFormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';
import { RouterLink } from '@angular/router';
import { Observable } from 'rxjs';
import { debounceTime, distinctUntilChanged } from 'rxjs/operators';

import { FurnitureAuthService } from '../auth/auth.service';
import { BaseFormModalComponent } from '../shared/components/base-form-modal.component';
import { ConfirmDialogService } from '../shared/confirm-dialog/confirm-dialog.service';
import { FormToastHelper } from '../shared/forms/form-toast.helper';
import { DynamicFormComponent } from '../shared/dynamic-form/dynamic-form.component';
import { FieldDef, FormValue } from '../shared/dynamic-form/types';
import { MobileSelectComponent } from '../shared/forms/mobile-select.component';
import { TagInputComponent } from '../shared/forms/tag-input.component';
import { injectContactTagSuggestions } from './contact-tag-suggestions';
import { UsersDirectoryService } from '../shared/services/users-directory.service';
import type { StandardFieldRendered } from '../standard-fields/types';
import { commonValidators, withRequiredIf } from '../shared/validators';
import { nullableTrim } from '@core/services/form.util';
import {
  Contact,
  ContactCreate,
  ContactDuplicateMatch,
  ContactUpdate,
  ContactsApiService,
} from './contacts-api.service';

/**
 * Modal that creates or edits a `Contact`. Splits the form into two
 * sections per the master plan:
 *   - "Standard" — the canonical columns on the contacts row
 *     (full_name, phone, email, source, tags).
 *   - "Custom"   — the dynamic block driven by
 *     `GET /custom-fields/contact/render`, rendered through
 *     `<app-dynamic-form>`. Nothing about custom fields is hardcoded
 *     here (rule 4).
 */
@Component({
  selector: 'app-contact-form-modal',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    ReactiveFormsModule,
    DynamicFormComponent,
    LucideAngularModule,
    RouterLink,
    MobileSelectComponent,
    TagInputComponent,
  ],
  templateUrl: './contact-form-modal.component.html',
})
export class ContactFormModalComponent extends BaseFormModalComponent {
  protected readonly entityType = 'contact';

  private readonly fb = inject(FormBuilder);
  private readonly api = inject(ContactsApiService);
  private readonly auth = inject(FurnitureAuthService);
  private readonly usersDir = inject(UsersDirectoryService);
  private readonly confirmDialog = inject(ConfirmDialogService);
  private readonly formToast = inject(FormToastHelper);
  protected readonly tagVocabulary = injectContactTagSuggestions();

  /** Custom-field dirty tracking. The dynamic form emits its value on
   *  render, so the first emission is the baseline; any later different
   *  value means the user changed a custom field. */
  private customBaseline: string | null = null;
  private customDirty = false;
  /** True while the discard-changes confirm is up, so Esc doesn't stack. */
  private confirming = false;

  protected renderCustomFields$(): Observable<FieldDef[]> {
    return this.api.renderFields();
  }

  /** User list for the Owner dropdown. */
  protected readonly users = toSignal(this.usersDir.list(), { initialValue: [] });

  /** `crm-mobile-select` shape for the Owner picker (sentinel
   *  "Unassigned" + one entry per active org user). */
  protected readonly ownerSelectOptions = computed<{ value: string; label: string }[]>(() => [
    { value: '', label: 'Unassigned' },
    ...this.users().map((u) => ({ value: u.id, label: u.full_name })),
  ]);

  /** Live duplicate-match banner. Populated by debounced phone/email
   * watchers; the user can still save through it (legitimate cases:
   * shared household phone). */
  protected readonly duplicates = signal<ContactDuplicateMatch[]>([]);

  /** When set, the modal opens in edit mode. Null → create mode. */
  @Input() set contact(value: Contact | null) {
    this._contact.set(value);
    if (value !== null) this.resetForm(value);
  }

  @Output() readonly save = new EventEmitter<{
    create?: ContactCreate;
    update?: ContactUpdate;
  }>();

  protected readonly _contact = signal<Contact | null>(null);

  readonly isEdit = computed(() => this._contact() !== null);

  readonly standard = this.fb.group({
    full_name: [
      '',
      [commonValidators.required, commonValidators.contactName, commonValidators.maxLength(255)],
    ],
    phone: ['+', [commonValidators.phone(), commonValidators.maxLength(32)]],
    email: ['', [commonValidators.email, commonValidators.maxLength(254)]],
    source: ['', [commonValidators.maxLength(64)]],
    tags: [[] as string[]],
    assigned_to_id: [''],
  });

  /** Ensure the phone control always begins with `+` so the user sees
   * the country-code affordance from the moment the field is focused.
   * Called on `(focus)`; if the value has been cleared, we re-seed the
   * `+`. Payload build in `onSubmit` treats a lone `+` as empty. */
  protected ensurePhonePrefix(): void {
    const value = this.standard.controls.phone.value ?? '';
    if (!value.startsWith('+')) {
      this.standard.controls.phone.setValue('+' + value.replace(/^\+*/, ''));
    }
  }

  /** Block Backspace / Delete when it would erase the leading `+`.
   * The customer can freely edit digits after `+`, but the country-code
   * prefix stays put. */
  protected onPhoneKeydown(event: KeyboardEvent): void {
    const input = event.target as HTMLInputElement;
    const start = input.selectionStart ?? 0;
    const end = input.selectionEnd ?? 0;
    if (event.key === 'Backspace' && start <= 1 && end <= 1) {
      event.preventDefault();
    } else if (event.key === 'Delete' && start === 0 && end === 0) {
      event.preventDefault();
    }
  }

  /** Override-driven validators on the standard FormGroup.
   *
   * The static "shape" validators (`commonValidators.email`, `commonValidators.maxLength`)
   * are always present — they're not overridable. `withRequiredIf` layers
   * `Validators.required` on top per the org's override choice. `full_name`
   * stays required always (registry locks it).
   */
  protected applyStandardValidators(map: Record<string, StandardFieldRendered>): void {
    // full_name — always required + not blank + max 255 (backend NOT NULL, backend max 255).
    this.standard.controls.full_name.setValidators([
      commonValidators.required,
      commonValidators.contactName,
      commonValidators.maxLength(255),
    ]);
    this.standard.controls.full_name.updateValueAndValidity({
      emitEvent: false,
    });

    this.standard.controls.phone.setValidators(
      withRequiredIf([commonValidators.phone(), commonValidators.maxLength(32)], map['phone']),
    );
    this.standard.controls.phone.updateValueAndValidity({ emitEvent: false });

    this.standard.controls.email.setValidators(
      withRequiredIf([commonValidators.email, commonValidators.maxLength(254)], map['email']),
    );
    this.standard.controls.email.updateValueAndValidity({ emitEvent: false });

    this.standard.controls.source.setValidators(
      withRequiredIf([commonValidators.maxLength(64)], map['source']),
    );
    this.standard.controls.source.updateValueAndValidity({ emitEvent: false });

    this.standard.controls.tags.setValidators(withRequiredIf([], map['tags']));
    this.standard.controls.tags.updateValueAndValidity({ emitEvent: false });
  }

  override ngOnInit(): void {
    super.ngOnInit();

    const existing = this._contact();
    if (existing) {
      this.resetForm(existing);
    } else {
      // Create mode: default Owner to the signed-in user.
      const me = this.auth.currentUserId();
      if (me) {
        this.standard.controls.assigned_to_id.setValue(me, {
          emitEvent: false,
        });
      }
    }

    // Live duplicate check on phone / email. Debounced so a typing user
    // doesn't fire one HTTP call per keystroke; distinctUntilChanged
    // skips re-asking when the value matches the last submitted query.
    this.standard.controls.phone.valueChanges
      .pipe(debounceTime(400), distinctUntilChanged(), takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.runDuplicateCheck());
    this.standard.controls.email.valueChanges
      .pipe(debounceTime(400), distinctUntilChanged(), takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.runDuplicateCheck());
  }

  private runDuplicateCheck(): void {
    const phone = (this.standard.controls.phone.value ?? '').trim();
    const email = (this.standard.controls.email.value ?? '').trim();
    if (!phone && !email) {
      this.duplicates.set([]);
      return;
    }
    const excludeId = this._contact()?.id ?? null;
    this.api
      .checkDuplicate({
        phone: phone || null,
        email: email || null,
        excludeId,
      })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (resp) => this.duplicates.set(resp.matches),
        // Failure here is non-fatal — duplicate-warning is best-effort.
        error: () => this.duplicates.set([]),
      });
  }

  protected onCustomValueChange(v: FormValue): void {
    this.customValue.set(v);
    const json = JSON.stringify(v);
    if (this.customBaseline === null) this.customBaseline = json;
    else if (json !== this.customBaseline) this.customDirty = true;
  }

  @HostListener('document:keydown.escape')
  protected onEscape(): void {
    if (!this.confirming) void this.requestClose();
  }

  /** Cancel / Esc / backdrop. Asks before throwing away typed changes. */
  protected async requestClose(): Promise<void> {
    if (this.submitting$()) return;
    if (this.standard.dirty || this.customDirty) {
      this.confirming = true;
      try {
        const ok = await this.confirmDialog.ask({
          title: 'Discard changes?',
          body: 'What you entered for this contact will be lost.',
          confirmLabel: 'Discard',
          danger: true,
        });
        if (!ok) return;
      } finally {
        this.confirming = false;
      }
    }
    this.cancel.emit();
  }

  protected onCustomValidityChange(valid: boolean): void {
    this.customValid.set(valid);
  }

  protected onSubmit(): void {
    if (this.standard.invalid) {
      this.standard.markAllAsTouched();
      const labels: Record<string, string> = {
        full_name: 'Name',
        phone: 'Phone',
        email: 'Email',
        source: 'Source',
        tags: 'Tags',
      };
      this.formToast.invalidFields(
        Object.entries(this.standard.controls)
          .filter(([, c]) => c.invalid)
          .map(([k]) => labels[k] ?? k),
      );
      return;
    }
    if (!this.customValid()) {
      // The dynamic-form's own per-field errors already surface; just
      // refuse to leave the modal open in an invalid state.
      this._submitError.set('Please fix the highlighted custom fields.');
      return;
    }
    this._submitError.set(null);

    const raw = this.standard.getRawValue();
    const phoneRaw = (raw.phone ?? '').trim();
    // A lone `+` (from the country-code prefill) means the user left
    // the field empty — send null, not `+`.
    const phone = phoneRaw === '' || phoneRaw === '+' ? null : phoneRaw;
    const payload: ContactCreate = {
      full_name: raw.full_name!.trim(),
      phone,
      email: nullableTrim(raw.email),
      source: nullableTrim(raw.source),
      tags: raw.tags ?? [],
      assigned_to_id: nullableTrim(raw.assigned_to_id),
      custom_data: this.customValue() as Record<string, unknown>,
    };

    if (this.isEdit()) {
      // Leave tags out unless the user changed them: sending the full
      // list would overwrite tags someone else added meanwhile (e.g. from
      // the lead page) and fire false `contact.tag_removed` events.
      const { tags, ...rest } = payload;
      this.save.emit({ update: this.tagsChanged(tags ?? []) ? payload : rest });
    } else {
      this.save.emit({ create: payload });
    }
  }

  private resetForm(contact: Contact): void {
    // Show a stored phone as-is; missing / blank falls back to the `+`
    // affordance so the customer still sees the country-code prompt in
    // edit mode. Legacy rows that were persisted without `+` (bare
    // digits from before the E.164 migration) are surfaced as-is —
    // the validator will flag them so the user re-enters properly.
    const storedPhone = contact.phone ?? '';
    this.standard.reset({
      full_name: contact.full_name,
      phone: storedPhone === '' ? '+' : storedPhone,
      email: contact.email ?? '',
      source: contact.source ?? '',
      tags: [...contact.tags],
      assigned_to_id: contact.assigned_to_id ?? '',
    });
    this.customValue.set(contact.custom_data as FormValue);
  }

  private tagsChanged(tags: string[]): boolean {
    const original = this._contact()?.tags ?? [];
    return tags.length !== original.length || tags.some((t) => !original.includes(t));
  }
}
