import { CommonModule } from '@angular/common';
import { FieldErrorComponent } from '../../shared/forms/field-error.component';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../shared/forms/mobile-select.component';
import { HttpErrorResponse } from '@angular/common/http';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  DestroyRef,
  ElementRef,
  HostListener,
  ViewChild,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import {
  AbstractControl,
  FormControl,
  FormGroup,
  ReactiveFormsModule,
  Validators,
} from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { LucideAngularModule } from 'lucide-angular';
import { EMPTY, Observable, of, timer } from 'rxjs';
import { catchError, distinctUntilChanged, map, switchMap } from 'rxjs/operators';

import { extractApiError } from '@core/services/api-error.util';
import { FurnitureAuthService } from '../../auth/auth.service';
import { StaffApiService, StaffListItem } from '../../staff/staff-api.service';
import { HasUnsavedChanges } from '../../shared/guards/unsaved-changes.guard';

import { ChannelChipComponent } from '../channel-chip.component';
import { TemplateReviewModalComponent } from '../review/template-review.modal';
import { TemplateStatusBadgeComponent } from '../template-status-badge.component';
import { TestSendModalComponent } from '../test-send/test-send.modal';
import {
  SmsDltMetadataPatch,
  TemplateChannel,
  TemplateCreatePayload,
  TemplateRead,
  TemplateUpdatePayload,
  TemplatesApiService,
} from '../templates-api.service';
import { VersionsDrawerComponent } from '../versions/versions-drawer.component';
import { EmailFormComponent, EmailFormGroup } from './email-form.component';
import { FbFormComponent, FbFormGroup } from './fb-form.component';
import { PreviewPaneComponent } from './preview-pane.component';
import { TemplateAttributionComponent } from './template-attribution.component';
import { PushFormComponent, PushFormGroup } from './push-form.component';
import { SmsFormComponent, SmsFormGroup } from './sms-form.component';
import { VariablePickerComponent } from './variable-picker.component';
import { WaFormComponent, WaFormGroup } from './wa-form.component';

/**
 * Template editor page — used for both `/new` and `/:id` routes.
 *
 * Owns:
 *   - The top-level "name + channel" form root.
 *   - The channel-specific sub-form (WA or Email today, others later).
 *   - The variable picker → focused-textarea routing.
 *   - The live preview pane.
 *   - Save / save-and-submit flows.
 *   - The 30s auto-save effect (only fires on already-saved drafts).
 *
 * Locked status: when the template's `internal_status` is in
 * (in_review, approved, published), the form controls are disabled +
 * a banner appears. The operator clicks "Move to draft" (visible to
 * reviewers via reject) which Step 8's review modal handles. v1 just
 * shows the banner — the unlock path lives in Step 8.
 */
type ChannelOption = '' | 'whatsapp' | 'email' | 'sms' | 'facebook' | 'instagram' | 'push';

const LOCKED_STATUSES = new Set(['in_review', 'approved', 'published']);

/** Cadence for the editor's external-status auto-poll. The Celery
 *  sweep refreshes the DB every 2 min; this bounds how quickly the
 *  editor's status badge reflects that refresh. 15 s keeps the badge
 *  feeling live without hammering the API when a template sits pending
 *  for a full 24 h. */
const EXTERNAL_STATUS_POLL_MS = 15_000;

/** Meta's WA template-name regex. Anything else is rejected as
 *  "Invalid parameter" (code 100) at ``/message_templates`` submission,
 *  so we enforce it client-side too — an operator hitting Submit-to-
 *  Meta with a title-cased name would otherwise waste a Meta round-trip
 *  and get a cryptic error banner instead of a fix hint. */
const WA_NAME_RE = /^[a-z0-9_]+$/;

/** Header toast auto-dismiss delay. */
const TOAST_DISMISS_MS = 5_000;

/** Auto-save fires this long after the last edit on a saved draft. */
const AUTO_SAVE_DELAY_MS = 30_000;

/** Operator-facing names for form controls, used to list what still
 *  needs fixing when a save is blocked by validation. */
const FIELD_LABELS: Record<string, string> = {
  name: 'Name',
  channel: 'Channel',
  body_text: 'Body',
  body_html: 'Email design',
  subject: 'Subject',
  preview_text: 'Preview text',
  header_text: 'Header text',
  footer_text: 'Footer',
  language: 'Language',
  category: 'Category',
  text: 'Button label',
  url: 'Button URL',
  phone_number: 'Button phone number',
  title: 'Title',
  action_url: 'Action URL',
  dlt_entity_id: 'DLT entity ID',
  dlt_template_id: 'DLT template ID',
  dlt_header: 'DLT sender header',
  dlt_principal_entity_id: 'DLT principal entity ID',
};

/** Human labels of every invalid control under `control` (deduped, in
 *  form order). A group-level error with no invalid child (e.g. the
 *  email "text or HTML body required" rule) reports as `groupLabel`. */
function invalidFieldLabels(control: AbstractControl, groupLabel: string): string[] {
  const out: string[] = [];
  const walk = (c: AbstractControl, key: string | null): void => {
    const children = (c as FormGroup).controls as
      | Record<string, AbstractControl>
      | AbstractControl[]
      | undefined;
    if (children) {
      const entries = Array.isArray(children)
        ? children.map((child) => [null, child] as const)
        : Object.entries(children);
      const before = out.length;
      for (const [k, child] of entries) walk(child, k);
      if (c.errors && out.length === before) out.push(groupLabel);
      return;
    }
    if (c.invalid) out.push((key && FIELD_LABELS[key]) || 'A field');
  };
  walk(control, null);
  return [...new Set(out)];
}

function waNameValidator(control: AbstractControl): { waName: true } | null {
  const v = (control.value as string | null) ?? '';
  if (!v) return null;
  return WA_NAME_RE.test(v) ? null : { waName: true };
}

@Component({
  selector: 'app-template-editor-page',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    CommonModule,
    ReactiveFormsModule,
    RouterLink,
    LucideAngularModule,
    ChannelChipComponent,
    TemplateAttributionComponent,
    TemplateStatusBadgeComponent,
    VariablePickerComponent,
    PreviewPaneComponent,
    WaFormComponent,
    EmailFormComponent,
    SmsFormComponent,
    FbFormComponent,
    PushFormComponent,
    TemplateReviewModalComponent,
    TestSendModalComponent,
    VersionsDrawerComponent,
    MobileSelectComponent,
    FieldErrorComponent,
  ],
  templateUrl: './template-editor.page.html',
})
export class TemplateEditorPageComponent implements HasUnsavedChanges {
  private readonly api = inject(TemplatesApiService);
  private readonly auth = inject(FurnitureAuthService);
  private readonly staffApi = inject(StaffApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);
  private readonly cdr = inject(ChangeDetectorRef);

  /** Attribution track — staff lookup for the "Created by X · Approved
   *  by Y" metadata bar above the form. Loaded once at page mount;
   *  missing ids fall back to `—` so the bar never breaks the layout. */
  protected readonly staffById = signal<Map<string, StaffListItem>>(new Map());

  protected staffName(userId: string | null): string {
    if (!userId) return '—';
    return this.staffById().get(userId)?.full_name ?? '—';
  }

  // --- header form ----------------------------------------------------

  protected readonly headerForm = new FormGroup({
    name: new FormControl<string>('', {
      nonNullable: true,
      validators: [Validators.required, Validators.maxLength(120)],
    }),
    channel: new FormControl<ChannelOption>('', {
      nonNullable: true,
      validators: [Validators.required],
    }),
  });

  /** Options list for the mobile channel picker — kept in sync with the
   *  native `<option>`s in the desktop select. */
  protected readonly channelOptions: ReadonlyArray<MobileSelectOption> = [
    { value: 'email', label: 'Email' },
    { value: 'whatsapp', label: 'WhatsApp' },
    { value: 'sms', label: 'SMS' },
    { value: 'push', label: 'Push notification' },
  ];

  /** Write the mobile-select's picked value back into the form control
   *  so downstream validation + sub-form builders behave identically. */
  protected onChannelPicked(value: string): void {
    this.headerForm.controls.channel.setValue(value as ChannelOption);
  }

  // --- channel sub-forms (lazy-built on channel choice) ---------------

  protected readonly waForm = signal<WaFormGroup | null>(null);
  protected readonly emailForm = signal<EmailFormGroup | null>(null);
  protected readonly smsForm = signal<SmsFormGroup | null>(null);
  // Step 13 — fb-form is reused for both Facebook Messenger AND
  // Instagram Direct (Meta's Messaging API is the same surface).
  protected readonly fbForm = signal<FbFormGroup | null>(null);
  protected readonly pushForm = signal<PushFormGroup | null>(null);

  // --- loaded template (null for /new) --------------------------------

  protected readonly template = signal<TemplateRead | null>(null);
  protected readonly loadError = signal<string | null>(null);
  protected readonly saveError = signal<string | null>(null);
  protected readonly toast = signal<string | null>(null);
  /** Warning-tone toasts (Meta rejected / paused, a usage hint) get an
   *  amber style + alert icon instead of the success check. */
  protected readonly toastIsWarning = computed(() =>
    /rejected|paused|click into/i.test(this.toast() ?? ''),
  );
  protected readonly saving = signal<boolean>(false);

  /** True when the operator has typed something since the last
   *  successful save (or the last template load). Drives the Save
   *  Draft button's disabled state so accidental double-saves + saves
   *  with nothing changed can't happen. Reset in `finishSave` and at
   *  the tail of `hydrateFromRow`. */
  protected readonly dirty = signal<boolean>(false);

  /** Reactive mirror of the channel form control. Form controls aren't
   *  signals on their own, so a plain ``computed`` reading
   *  ``headerForm.controls.channel.value`` never re-evaluates when the
   *  user picks a channel — the effect below wouldn't fire, no sub-form
   *  would be built, and the "Pick a channel above" fallback would
   *  stay rendered forever. ``toSignal`` bridges the form's
   *  ``valueChanges`` stream into a signal so the rest of the reactive
   *  graph updates on selection. */
  private readonly channelValueSignal = toSignal(this.headerForm.controls.channel.valueChanges, {
    initialValue: this.headerForm.controls.channel.value,
  });

  /** Reactive mirror of the name control. Same reasoning as
   *  ``channelValueSignal`` — the WhatsApp snake_case validation hint
   *  reads this so the red inline error clears the moment the user
   *  types a valid character (previously the red text lingered
   *  because a plain ``computed`` didn't retrigger on form typing). */
  private readonly nameValueSignal = toSignal(this.headerForm.controls.name.valueChanges, {
    initialValue: this.headerForm.controls.name.value,
  });

  protected readonly channel = computed<TemplateChannel | null>(() => {
    const t = this.template();
    if (t) return t.channel;
    const c = this.channelValueSignal();
    return c === '' ? null : (c as TemplateChannel);
  });

  protected readonly locked = computed(() => {
    const t = this.template();
    if (t === null) return false;
    // Meta-immutable states — editing a Meta-approved or pending-review
    // template breaks the external contract. Never unlock these.
    if (t.external_status === 'approved' || t.external_status === 'pending') {
      return true;
    }
    // Internal review lock — junior roles stay locked as before, but
    // holders of ``templates.publish`` (Owner + Admin) can edit through
    // in_review / approved / published states directly.
    if (!LOCKED_STATUSES.has(t.internal_status)) return false;
    return !this.canPublish();
  });

  /** Why the template is locked, so the header banner can show
   *  guidance the operator can actually act on:
   *
   *  * ``meta_approved`` — WhatsApp has approved the template body.
   *    It's part of Meta's stored template — editing locally would
   *    diverge from what Meta actually sends. Only escape: archive
   *    this row and author a new template with the changes you want.
   *  * ``meta_pending`` — awaiting Meta review. Locked so the body
   *    we submitted stays the same until Meta responds. Refresh
   *    status to speed the check.
   *  * ``internal_pending`` — internal_status = ``in_review``.
   *    A CRM reviewer with the review permission needs to approve
   *    or reject before edits reopen.
   *  * ``internal_approved`` — internal_status = ``approved``.
   *    Review passed; template is queued for publish (or awaiting
   *    external submission for WhatsApp). Publisher unlocks by
   *    clicking Publish.
   *  * ``internal_published`` — internal_status = ``published``.
   *    Live template — campaigns / automations may already reference
   *    it. Editing in place would silently change what customers
   *    receive; the guidance is "archive + author a versioned copy."
   *  * ``null`` — not locked.
   */
  protected readonly lockKind = computed<
    | 'meta_approved'
    | 'meta_pending'
    | 'internal_pending'
    | 'internal_approved'
    | 'internal_published'
    | null
  >(() => {
    const t = this.template();
    if (t === null || !this.locked()) return null;
    if (t.external_status === 'approved') return 'meta_approved';
    if (t.external_status === 'pending') return 'meta_pending';
    if (t.internal_status === 'in_review') return 'internal_pending';
    if (t.internal_status === 'approved') return 'internal_approved';
    if (t.internal_status === 'published') return 'internal_published';
    return null;
  });

  /** ``true`` when channel = whatsapp and the current name value fails
   *  Meta's snake_case regex. Drives the red hint text + the "Fix to
   *  snake_case" button in the header row. */
  protected readonly waNameInvalid = computed<boolean>(() => {
    if (this.channel() !== 'whatsapp') return false;
    const v = this.nameValueSignal() ?? '';
    if (!v) return false;
    return !WA_NAME_RE.test(v);
  });

  /** One-click transform: "Diwali Sale" → "diwali_sale". Lowercases,
   *  replaces runs of non-alphanumerics with a single underscore,
   *  trims leading/trailing underscores. */
  protected normaliseWaName(): void {
    const raw = this.headerForm.controls.name.value ?? '';
    const clean = raw
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '');
    if (clean && clean !== raw) {
      this.headerForm.controls.name.setValue(clean);
    }
  }

  protected readonly canWrite = computed(() => this.auth.hasPermission('templates.write'));
  protected readonly canReview = computed(() => this.auth.hasPermission('templates.review'));
  protected readonly canPublish = computed(() => this.auth.hasPermission('templates.publish'));
  /** Active/inactive toggle visibility. Owner + Admin by default;
   *  grant `templates.activate` on any custom role to hand them the
   *  toggle without unlocking author / publish. */
  protected readonly canActivate = computed(() => this.auth.hasPermission('templates.activate'));
  protected readonly canSubmitExternal = computed(() =>
    this.auth.hasPermission('templates.submit_external'),
  );

  // --- header-button visibility (Step 8 + Step 9) ---------------------

  /** Owner / Admin (or any custom role with `templates.publish`) on a
   *  draft: skip the pointless three-click review round-trip and
   *  publish the draft in one shot. Backend `publish()` already
   *  supports `draft → published` when the caller can publish. */
  protected readonly showPublishDirectButton = computed(() => {
    const t = this.template();
    return (
      t !== null &&
      t.internal_status === 'draft' &&
      this.canWrite() &&
      this.canPublish() &&
      !this.locked()
    );
  });
  /** Employees / roles WITHOUT publish rights on a draft: send the
   *  template to the Admin/Owner queue for approval. Distinct from
   *  the WhatsApp-side "Submit to WhatsApp for approval" button which
   *  fires much later, after publish, on the WhatsApp channel only. */
  protected readonly showSubmitForApprovalButton = computed(() => {
    const t = this.template();
    return (
      t !== null &&
      t.internal_status === 'draft' &&
      this.canWrite() &&
      !this.canPublish() &&
      !this.locked()
    );
  });
  protected readonly showReviewButton = computed(() => {
    const t = this.template();
    return t !== null && t.internal_status === 'in_review' && this.canReview();
  });
  protected readonly showPublishButton = computed(() => {
    const t = this.template();
    return t !== null && t.internal_status === 'approved' && this.canPublish();
  });
  protected readonly showArchiveButton = computed(() => {
    const t = this.template();
    return t !== null && t.internal_status !== 'archived' && this.canWrite();
  });
  protected readonly showTestSendButton = computed(() => this.template() !== null);
  protected readonly showVersionsButton = computed(() => this.template() !== null);
  protected readonly isWhatsAppTemplate = computed(() => this.template()?.channel === 'whatsapp');
  /** Step 9 — Submit-to-Meta is visible only on WhatsApp templates that
   *  are published (or approved internally) AND whose external status
   *  is either n_a (never submitted) or rejected (resubmission).
   *  Anything else (pending / already approved on Meta) hides it. */
  protected readonly showSubmitExternalButton = computed(() => {
    const t = this.template();
    if (t === null) return false;
    if (t.channel !== 'whatsapp') return false;
    if (!this.canSubmitExternal()) return false;
    const internalOk = t.internal_status === 'published' || t.internal_status === 'approved';
    const externalOk = t.external_status === 'n_a' || t.external_status === 'rejected';
    return internalOk && externalOk;
  });
  /** Step 14 — Resubmit affordance for Meta-rejected templates. Moves
   *  the template back to draft + clears external_status to n_a so
   *  the operator can edit and re-submit. */
  protected readonly showResubmitButton = computed(() => {
    const t = this.template();
    if (t === null) return false;
    if (t.channel !== 'whatsapp') return false;
    if (!this.canWrite()) return false;
    return t.external_status === 'rejected';
  });
  /** Owners / Admins who can publish AND submit to Meta fix a rejected
   *  template in one click: save → back to draft → publish → submit. */
  protected readonly showOneStepResubmit = computed(
    () => this.showResubmitButton() && this.canPublish() && this.canSubmitExternal(),
  );
  protected readonly rejectionReason = signal<string | null>(null);

  /** Reviewer's reject / request-changes note, shown to the author while
   *  the template is back in draft. */
  protected readonly reviewNote = computed(() => {
    const t = this.template();
    if (!t || t.internal_status !== 'draft') return null;
    if (t.last_reviewed_action !== 'reject' && t.last_reviewed_action !== 'request_changes') {
      return null;
    }
    return {
      action: t.last_reviewed_action,
      note: t.last_review_note ?? null,
      by: this.staffName(t.last_reviewed_by_user_id),
    };
  });

  protected readonly confirmArchiveOpen = signal(false);
  protected readonly duplicating = signal(false);

  // --- modal / drawer state ------------------------------------------

  protected readonly reviewModalOpen = signal<boolean>(false);
  protected readonly testSendModalOpen = signal<boolean>(false);
  protected readonly versionsDrawerOpen = signal<boolean>(false);
  protected readonly transitioning = signal<string | null>(null);

  protected readonly currentBody = signal<string>('');
  protected readonly currentSubject = signal<string | null>(null);
  /** Email HTML design for the live preview (null on other channels). */
  protected readonly currentBodyHtml = signal<string | null>(null);

  // WhatsApp preview extras — updated from the wa-form valueChanges
  // subscription below so the preview bubble renders the operator's
  // header / footer / buttons live as they type.
  protected readonly currentWaHeaderType = signal<'' | 'text' | 'image' | 'video' | 'document'>('');
  protected readonly currentWaHeaderText = signal<string>('');
  protected readonly currentWaFooter = signal<string>('');
  protected readonly currentWaButtons = signal<
    Array<{
      type: 'url' | 'phone_number' | 'quick_reply';
      text: string;
      url: string | null;
      phone_number: string | null;
    }>
  >([]);

  // The textarea / input the variable-picker click should insert into.
  private focusedField: HTMLTextAreaElement | HTMLInputElement | null = null;
  protected readonly trackFocus = (el: HTMLTextAreaElement | HTMLInputElement): void => {
    this.focusedField = el;
  };

  // --- auto-save scaffolding -----------------------------------------

  private autoSaveTimer: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    // Header-form edits (name + channel) flip the dirty flag so the
    // Save Draft button re-enables. Sub-form edits go through
    // scheduleAutoSave(), which also flips dirty.
    this.headerForm.valueChanges
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.dirty.set(true));

    // Attribution track — hydrate staff list once so the metadata bar
    // can resolve created_by / last_reviewed_by ids to display names.
    // Failure is non-fatal; the bar just shows `—`.
    this.staffApi
      .list()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (rows) => {
          const map = new Map<string, StaffListItem>();
          for (const r of rows) map.set(r.id, r);
          this.staffById.set(map);
        },
        error: () => undefined,
      });

    // React to channel selection — build the matching sub-form if it
    // doesn't exist yet, clear the unused one.
    effect(() => {
      const channel = this.channel();
      // Meta requires WA template names to match `[a-z0-9_]+` — attach
      // that validator when the channel is WhatsApp, drop it otherwise.
      const nameCtrl = this.headerForm.controls.name;
      const baseValidators = [Validators.required, Validators.maxLength(120)];
      if (channel === 'whatsapp') {
        nameCtrl.setValidators([...baseValidators, waNameValidator]);
      } else {
        nameCtrl.setValidators(baseValidators);
      }
      nameCtrl.updateValueAndValidity({ emitEvent: false });
      if (channel === 'whatsapp' && this.waForm() === null) {
        this.waForm.set(WaFormComponent.build());
      }
      if (channel === 'email' && this.emailForm() === null) {
        this.emailForm.set(EmailFormComponent.build());
      }
      if (channel === 'sms' && this.smsForm() === null) {
        this.smsForm.set(SmsFormComponent.build());
      }
      if ((channel === 'facebook' || channel === 'instagram') && this.fbForm() === null) {
        this.fbForm.set(FbFormComponent.build());
      }
      if (channel === 'push' && this.pushForm() === null) {
        this.pushForm.set(PushFormComponent.build());
      }
    });

    // Wire body / subject signals from whichever sub-form is active so
    // the preview pane updates as the operator types.
    effect((onCleanup) => {
      const channel = this.channel();
      if (channel === 'whatsapp') {
        const f = this.waForm();
        if (!f) return;
        const syncWaExtras = (): void => {
          this.currentWaHeaderType.set(f.controls.header_type.value);
          this.currentWaHeaderText.set(f.controls.header_text.value ?? '');
          this.currentWaFooter.set(f.controls.footer_text.value ?? '');
          this.currentWaButtons.set(
            f.controls.buttons.controls.map((b) => ({
              type: b.controls.type.value,
              text: b.controls.text.value ?? '',
              url: (b.controls.url.value ?? '').trim() || null,
              phone_number: (b.controls.phone_number.value ?? '').trim() || null,
            })),
          );
        };
        const sub = f.controls.body_text.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBody.set(v ?? '');
            this.scheduleAutoSave();
          });
        // Every WA-form value change (header type/text, footer,
        // any button field) re-derives the preview extras + fires
        // the auto-save timer.
        const subWa = f.valueChanges.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => {
          syncWaExtras();
          this.scheduleAutoSave();
        });
        this.currentBody.set(f.controls.body_text.value);
        this.currentSubject.set(null);
        syncWaExtras();
        onCleanup(() => {
          sub.unsubscribe();
          subWa.unsubscribe();
        });
      } else if (channel === 'email') {
        const f = this.emailForm();
        if (!f) return;
        const subBody = f.controls.body_text.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBody.set(v ?? '');
            this.scheduleAutoSave();
          });
        const subSubject = f.controls.subject.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentSubject.set(v ?? '');
            this.scheduleAutoSave();
          });
        const subHtml = f.controls.body_html.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBodyHtml.set(v || null);
            this.scheduleAutoSave();
          });
        this.currentBody.set(f.controls.body_text.value);
        this.currentSubject.set(f.controls.subject.value);
        this.currentBodyHtml.set(f.controls.body_html.value || null);
        onCleanup(() => {
          subBody.unsubscribe();
          subSubject.unsubscribe();
          subHtml.unsubscribe();
          this.currentBodyHtml.set(null);
        });
      } else if (channel === 'sms') {
        const f = this.smsForm();
        if (!f) return;
        const subBody = f.controls.body_text.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBody.set(v ?? '');
            this.scheduleAutoSave();
          });
        // The DLT fields are saved together with body_text. Any
        // change schedules the auto-save so the operator doesn't
        // need to remember to click "Save draft" after editing IDs.
        const subDlt = f.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe(() => this.scheduleAutoSave());
        this.currentBody.set(f.controls.body_text.value);
        this.currentSubject.set(null);
        onCleanup(() => {
          subBody.unsubscribe();
          subDlt.unsubscribe();
        });
      } else if (channel === 'facebook' || channel === 'instagram') {
        const f = this.fbForm();
        if (!f) return;
        const subBody = f.controls.body_text.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBody.set(v ?? '');
            this.scheduleAutoSave();
          });
        // Quick-reply add/remove/edit also schedules the auto-save.
        const subQr = f.controls.quick_replies.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe(() => this.scheduleAutoSave());
        this.currentBody.set(f.controls.body_text.value);
        this.currentSubject.set(null);
        onCleanup(() => {
          subBody.unsubscribe();
          subQr.unsubscribe();
        });
      } else if (channel === 'push') {
        const f = this.pushForm();
        if (!f) return;
        const subTitle = f.controls.title.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentSubject.set(v ?? '');
            this.scheduleAutoSave();
          });
        const subBody = f.controls.body_text.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe((v) => {
            this.currentBody.set(v ?? '');
            this.scheduleAutoSave();
          });
        const subUrl = f.controls.action_url.valueChanges
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe(() => this.scheduleAutoSave());
        this.currentBody.set(f.controls.body_text.value);
        this.currentSubject.set(f.controls.title.value);
        onCleanup(() => {
          subTitle.unsubscribe();
          subBody.unsubscribe();
          subUrl.unsubscribe();
        });
      }
    });

    // Load existing template when the route carries an `:id` (or stays
    // empty for the `/new` path). switchMap cancels an in-flight load
    // when the id changes, so a slow response for the previous template
    // can never paint over the one now being opened.
    this.route.paramMap
      .pipe(
        map((params) => params.get('id')),
        distinctUntilChanged(),
        switchMap((id) => {
          this.clearAutoSave();
          this.loadError.set(null);
          this.rejectionReason.set(null);
          if (!id) return EMPTY;
          return this.api.get(id).pipe(
            catchError((err: HttpErrorResponse) => {
              this.loadError.set(extractApiError(err) ?? 'Could not load template.');
              return EMPTY;
            }),
          );
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((row) => this.hydrateFromRow(row));

    // The auto-save timer must never outlive the page.
    this.destroyRef.onDestroy(() => this.clearAutoSave());

    // Toasts fade on their own after a few seconds.
    effect((onCleanup) => {
      if (!this.toast()) return;
      const timer = setTimeout(() => this.toast.set(null), TOAST_DISMISS_MS);
      onCleanup(() => clearTimeout(timer));
    });

    // Auto-poll for external-status updates while a WhatsApp template
    // sits in ``pending`` or ``paused`` (Meta hasn't ruled yet). The
    // Celery sweep refreshes the DB every 2 min; polling the DB every
    // 15 s keeps the editor's status badge current without an operator
    // click. The effect self-cancels the moment status leaves the
    // pending/paused set — approved / rejected / n_a rows never poll.
    effect((onCleanup) => {
      const t = this.template();
      if (
        !t ||
        t.channel !== 'whatsapp' ||
        (t.external_status !== 'pending' && t.external_status !== 'paused')
      ) {
        return;
      }
      const id = t.id;
      const sub = timer(EXTERNAL_STATUS_POLL_MS, EXTERNAL_STATUS_POLL_MS)
        .pipe(switchMap(() => this.api.get(id)))
        .subscribe({
          next: (row) => {
            const current = this.template();
            // Route may have changed to a different template mid-poll;
            // drop the reply so we don't clobber the new one.
            if (!current || current.id !== row.id) return;
            if (current.external_status === row.external_status) return;
            this.applyTransition(row, `Meta status: ${row.external_status}`);
            if (row.external_status === 'rejected') {
              this.loadExternalStatus(row.id);
            }
          },
          error: () => {
            // Non-fatal — a transient blip just delays the next tick;
            // the sweep + next successful poll will catch up.
          },
        });
      onCleanup(() => sub.unsubscribe());
    });
  }

  // --- load / hydrate -------------------------------------------------

  /** Rebuild every form from a server row — used on load and after a
   *  version restore, so the editor always shows exactly what's saved. */
  private hydrateFromRow(row: TemplateRead): void {
    this.template.set(row);
    this.rejectionReason.set(null);
    this.headerForm.controls.name.setValue(row.name);
    this.headerForm.controls.channel.setValue(row.channel as ChannelOption);
    // Always build FRESH sub-forms on load. Reusing the existing
    // FormGroup + patching in place keeps the same object reference,
    // which under zoneless change detection means the child sub-form
    // component's `form()` input signal doesn't fire — the child
    // template's direct reads (e.g. `form().controls.category.value
    // === cat.value` in the WA category picker) don't re-evaluate,
    // and the page appears empty until the operator clicks/types
    // and forces a CD tick. A brand-new FormGroup reference makes
    // the signal write actually notify subscribers.
    if (row.channel === 'whatsapp') {
      const f = WaFormComponent.build();
      f.patchValue({
        body_text: row.body_text,
        language: row.language,
        category: (row.whatsapp?.category ?? 'marketing') as
          | 'marketing'
          | 'utility'
          | 'authentication',
        header_type: (row.whatsapp?.header_type ?? '') as
          | ''
          | 'text'
          | 'image'
          | 'video'
          | 'document',
        header_text: row.whatsapp?.header_text ?? '',
        footer_text: row.whatsapp?.footer_text ?? '',
      });
      // Rebuild the buttons FormArray from the loaded row —
      // patchValue can't add FormGroups to a FormArray.
      f.controls.buttons.clear({ emitEvent: false });
      for (const b of row.whatsapp?.buttons ?? []) {
        const group = WaFormComponent.buildButton({
          type: b.type,
          text: b.text,
          url: b.url ?? '',
          phone_number: b.phone_number ?? '',
        });
        // Wire the sibling-clear subscription for buttons loaded
        // from the server — new-add via `addButton` in the child
        // component wires it too. Without this, a hydrated URL
        // button whose type is switched to Phone keeps the URL
        // field populated and the payload ends up mixed.
        WaFormComponent.wireSiblingClear(group);
        f.controls.buttons.push(group);
      }
      this.waForm.set(f);
    } else if (row.channel === 'email') {
      const f = EmailFormComponent.build();
      f.patchValue({
        subject: row.subject ?? '',
        preview_text: row.preview_text ?? '',
        body_text: row.body_text,
        // Campaigns v1 Step 04 — hydrate HTML body + fallback flag.
        body_html: row.body_html ?? '',
        body_text_fallback_auto: row.body_text_fallback_auto,
      });
      this.emailForm.set(f);
    } else if (row.channel === 'sms') {
      const f = SmsFormComponent.build();
      f.patchValue({ body_text: row.body_text });
      this.smsForm.set(f);
      this.loadSmsDltMetadata(row.id);
    } else if (row.channel === 'facebook' || row.channel === 'instagram') {
      // Step 13 — quick replies aren't persisted at the central
      // model level yet; they'll round-trip once the FB/IG
      // adapter ships. body_text is the source of truth in v1.
      const f = FbFormComponent.build();
      f.patchValue({ body_text: row.body_text });
      this.fbForm.set(f);
    } else if (row.channel === 'push') {
      // Push title repurposes the central `subject` column per
      // the models docstring. action_url isn't persisted yet —
      // it'll round-trip when the push provider adapter lands.
      const f = PushFormComponent.build();
      f.patchValue({
        title: row.subject ?? '',
        body_text: row.body_text,
      });
      this.pushForm.set(f);
    }
    this.applyLockState();
    // Step 14 — Meta's rejection_reason lives on the WA extension
    // row, surfaced through GET /external-status. Fetch it when
    // we land on a rejected WA template so the banner can render.
    if (row.channel === 'whatsapp' && row.external_status === 'rejected') {
      this.loadExternalStatus(row.id);
    }
    // Hydration is done — the patchValue / setValue calls above
    // fired valueChanges which flipped dirty to true. Reset it
    // so the Save Draft button starts disabled after load; user
    // input will re-enable it.
    this.dirty.set(false);

    // Zoneless CD kick — both the parent header (which binds the
    // channel dropdown to `headerForm.controls.channel.value`, a
    // plain getter with no signal dependency) AND the child sub-
    // form (whose template reads raw FormGroup state, e.g. the WA
    // category cards) can render stale on the very first paint.
    // Angular's default reactivity scheduler will eventually run
    // CD via signal writes above, but the first paint fires before
    // that microtask settles — which is why the operator sees the
    // page load blank until any keystroke or click forces a CD
    // tick.
    //
    // Two-step guarantee:
    //   1. Fire each sub-form's valueChanges so the child's
    //      FormGroup directive re-writes the DOM with loaded
    //      values + the parent's preview effect refreshes.
    //   2. Force `detectChanges()` so ALL template bindings
    //      (including the parent's `[value]="…channel.value"` on
    //      the channel picker) re-evaluate against the loaded
    //      state instead of waiting for the async scheduler.
    queueMicrotask(() => {
      this.waForm()?.updateValueAndValidity({ emitEvent: true });
      this.emailForm()?.updateValueAndValidity({ emitEvent: true });
      this.smsForm()?.updateValueAndValidity({ emitEvent: true });
      this.fbForm()?.updateValueAndValidity({ emitEvent: true });
      this.pushForm()?.updateValueAndValidity({ emitEvent: true });
      // valueChanges emitted above would re-flip dirty via the
      // sub-form's scheduleAutoSave path, so re-clear it once more.
      this.dirty.set(false);
      this.cdr.detectChanges();
    });
  }

  /** Enable / disable every form from the single source of truth,
   *  `locked()` (Meta state + internal review + the caller's publish
   *  right). The channel stays disabled once the template exists. */
  private applyLockState(): void {
    const forms = [
      this.headerForm,
      this.waForm(),
      this.emailForm(),
      this.smsForm(),
      this.fbForm(),
      this.pushForm(),
    ];
    if (this.locked()) {
      for (const f of forms) f?.disable({ emitEvent: false });
      return;
    }
    for (const f of forms) f?.enable({ emitEvent: false });
    if (this.template()) this.headerForm.controls.channel.disable({ emitEvent: false });
  }

  private loadSmsDltMetadata(templateId: string): void {
    this.api
      .getSmsMetadata(templateId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (meta) => {
          const f = this.smsForm();
          if (!f) return;
          f.patchValue(
            {
              dlt_entity_id: meta.dlt_entity_id ?? '',
              dlt_template_id: meta.dlt_template_id ?? '',
              dlt_content_category: meta.dlt_content_category,
              dlt_header: meta.dlt_header ?? '',
              dlt_principal_entity_id: meta.dlt_principal_entity_id ?? '',
              dlt_template_status: meta.dlt_template_status,
            },
            { emitEvent: false },
          );
        },
        error: () => {
          // Non-fatal — the form falls back to its defaults (pending
          // / transactional) and the operator can still save body
          // text. A real error surface lives on the next save.
        },
      });
  }

  // --- variable insertion --------------------------------------------

  protected onInsertVariable(token: string): void {
    if (this.locked() || !this.canWrite()) return;
    const el = this.focusedField;
    if (!el) {
      this.toast.set('Click into the field you want before picking a variable.');
      return;
    }
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    const before = el.value.slice(0, start);
    const after = el.value.slice(end);
    const next = `${before}${token}${after}`;
    el.value = next;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    const caret = start + token.length;
    el.setSelectionRange(caret, caret);
    el.focus();
  }

  // --- save / save & submit ------------------------------------------

  private buildPayload(): TemplateCreatePayload | TemplateUpdatePayload {
    const channel = this.channel();
    if (channel === 'whatsapp') {
      const f = this.waForm();
      // Serialise the WA extension fields — omit anything the operator
      // didn't fill so the backend's ``whatsapp`` sub-payload only
      // carries meaningful values. Empty strings map to nulls so
      // Pydantic's `str_strip_whitespace + None` normalises cleanly.
      const headerType = (f?.controls.header_type.value ?? '') as string;
      const headerText = (f?.controls.header_text.value ?? '').trim();
      const footerText = (f?.controls.footer_text.value ?? '').trim();
      const buttons = (f?.controls.buttons.controls ?? [])
        .map((b) => ({
          type: b.controls.type.value,
          text: (b.controls.text.value ?? '').trim(),
          url: (b.controls.url.value ?? '').trim() || null,
          phone_number: (b.controls.phone_number.value ?? '').trim() || null,
        }))
        .filter((b) => b.text.length > 0);
      const waPayload: {
        category?: 'marketing' | 'utility' | 'authentication' | null;
        header_type?: 'text' | 'image' | 'video' | 'document' | null;
        header_text?: string | null;
        footer_text?: string | null;
        buttons?: typeof buttons | null;
      } = {};
      // Always send the WA category — the extension row's category is
      // NOT NULL and the backend defaults to marketing if absent.
      waPayload.category = f?.controls.category.value ?? 'marketing';
      if (headerType) waPayload.header_type = headerType as 'text' | 'image' | 'video' | 'document';
      if (headerText) waPayload.header_text = headerText;
      if (footerText) waPayload.footer_text = footerText;
      if (buttons.length > 0) waPayload.buttons = buttons;
      const base: TemplateCreatePayload = {
        name: this.headerForm.controls.name.value,
        channel: 'whatsapp' as const,
        // Central `category` uses the send-guard taxonomy (marketing /
        // transactional / service) which is different from Meta's WA
        // taxonomy. Default to marketing here; the WA-specific value
        // rides on the whatsapp sub-payload.
        category: 'marketing',
        language: f?.controls.language.value ?? 'en',
        body_text: f?.controls.body_text.value ?? '',
        whatsapp: waPayload,
      };
      return base;
    }
    if (channel === 'sms') {
      const f = this.smsForm();
      return {
        name: this.headerForm.controls.name.value,
        channel: 'sms' as const,
        language: 'en',
        body_text: f?.controls.body_text.value ?? '',
      };
    }
    if (channel === 'facebook' || channel === 'instagram') {
      const f = this.fbForm();
      return {
        name: this.headerForm.controls.name.value,
        channel,
        language: 'en',
        body_text: f?.controls.body_text.value ?? '',
      };
    }
    if (channel === 'push') {
      const f = this.pushForm();
      return {
        name: this.headerForm.controls.name.value,
        channel: 'push' as const,
        language: 'en',
        body_text: f?.controls.body_text.value ?? '',
        // Push title rides on the central `subject` column.
        subject: f?.controls.title.value ?? '',
      };
    }
    // Email.
    const f = this.emailForm();
    const emailHtml = (f?.controls.body_html.value ?? '').trim();
    return {
      name: this.headerForm.controls.name.value,
      channel: 'email' as const,
      language: 'en',
      body_text: f?.controls.body_text.value ?? '',
      // Campaigns v1 Step 04 — Email HTML body + fallback flag.
      // Empty string → null so the backend validator treats it as
      // "not provided" (min_length=1 semantics for the schema).
      body_html: emailHtml.length > 0 ? emailHtml : null,
      body_text_fallback_auto: f?.controls.body_text_fallback_auto.value ?? true,
      subject: f?.controls.subject.value ?? '',
      preview_text: f?.controls.preview_text.value || null,
    };
  }

  private buildSmsDltPatch(): SmsDltMetadataPatch | null {
    const f = this.smsForm();
    if (!f) return null;
    const v = f.getRawValue();
    return {
      dlt_entity_id: v.dlt_entity_id || null,
      dlt_template_id: v.dlt_template_id || null,
      dlt_content_category: v.dlt_content_category,
      dlt_header: v.dlt_header || null,
      dlt_principal_entity_id: v.dlt_principal_entity_id || null,
      dlt_template_status: v.dlt_template_status,
    };
  }

  /** Save the template. `auto` = fired by the auto-save timer: it
   *  stays silent (no validation popup) and only runs when there is
   *  something unsaved and nothing else is saving. */
  protected save(opts: { auto?: boolean } = {}): void {
    const auto = !!opts.auto;
    this.clearAutoSave();
    if (this.locked()) return;
    if (!this.canWrite()) return;
    if (this.saving()) return;
    if (auto && !this.dirty()) return;
    const channel = this.channel();
    if (!channel) {
      if (!auto) this.saveError.set('Pick a channel before saving.');
      return;
    }
    const subForm = this.activeSubForm();
    if (this.headerForm.invalid || subForm?.invalid) {
      // Auto-save never nags — the operator is mid-edit.
      if (auto) return;
      this.reportInvalidFields();
      return;
    }
    this.saveError.set(null);
    this.saving.set(true);
    const existing = this.template();
    const payload = this.buildPayload();
    const obs = existing
      ? this.api.update(existing.id, this.toUpdatePayload(payload))
      : this.api.create(payload as TemplateCreatePayload);
    this.subscribeSave(obs, !existing);
  }

  /** The active channel's sub-form (null before a channel is picked). */
  private activeSubForm(): FormGroup | null {
    switch (this.channel()) {
      case 'whatsapp':
        return this.waForm();
      case 'sms':
        return this.smsForm();
      case 'facebook':
      case 'instagram':
        return this.fbForm();
      case 'push':
        return this.pushForm();
      case 'email':
        return this.emailForm();
      default:
        return null;
    }
  }

  /** Mark every field touched, name the invalid ones in the error
   *  banner and bring the first into view. */
  private reportInvalidFields(): void {
    const channel = this.channel();
    const subForm = this.activeSubForm();
    this.headerForm.markAllAsTouched();
    subForm?.markAllAsTouched();
    const labels = [
      ...invalidFieldLabels(this.headerForm, 'Name'),
      ...(subForm ? invalidFieldLabels(subForm, channel === 'email' ? 'Email body' : 'Body') : []),
    ];
    const unique = [...new Set(labels)];
    this.saveError.set(
      unique.length > 0
        ? `Fix ${unique.length === 1 ? 'this field' : 'these fields'}: ${unique.join(', ')}.`
        : 'Fix the highlighted fields and try again.',
    );
    // Bring the first highlighted field into view.
    queueMicrotask(() => {
      const first = document.querySelector<HTMLElement>(
        '.tpl-validate :is(input, textarea, select).ng-invalid',
      );
      first?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      first?.focus({ preventScroll: true });
    });
  }

  /** `channel` is immutable after first save — TemplateUpdate rejects it
   *  ("Extra inputs are not permitted", ``extra=forbid``). buildPayload()
   *  always emits it because create needs it; strip it for PATCH. */
  private toUpdatePayload(
    payload: TemplateCreatePayload | TemplateUpdatePayload,
  ): TemplateUpdatePayload {
    const cloned = { ...(payload as TemplateCreatePayload) } as Record<string, unknown>;
    delete cloned['channel'];
    return cloned as TemplateUpdatePayload;
  }

  private subscribeSave(obs: Observable<TemplateRead>, isNew: boolean): void {
    obs.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: (row) => {
        if (row.channel === 'sms') {
          const dltPatch = this.buildSmsDltPatch();
          if (dltPatch) {
            this.api
              .patchSmsMetadata(row.id, dltPatch)
              .pipe(takeUntilDestroyed(this.destroyRef))
              .subscribe({
                next: () => this.finishSave(row, isNew),
                error: (err: HttpErrorResponse) => {
                  // Central row saved; only the DLT patch failed. The
                  // toast nudges the operator to retry so they don't
                  // think the whole save was lost.
                  this.saving.set(false);
                  this.template.set(row);
                  this.saveError.set(
                    extractApiError(err) ?? 'Saved the body, but DLT metadata failed to save.',
                  );
                },
              });
            return;
          }
        }
        this.finishSave(row, isNew);
      },
      error: (err: HttpErrorResponse) => {
        this.saving.set(false);
        this.saveError.set(extractApiError(err) ?? 'Could not save template.');
      },
    });
  }

  private finishSave(row: TemplateRead, isNew: boolean): void {
    this.saving.set(false);
    this.template.set(row);
    this.toast.set(`Saved · v${row.current_version}`);
    // Reset the dirty flag AFTER `template.set(row)` — the effects
    // that rebuild sub-form state on template change fire valueChanges
    // during hydration, which would otherwise flip dirty right back on.
    this.dirty.set(false);
    if (isNew) {
      void this.router.navigate(['/user/templates', row.id], {
        replaceUrl: true,
      });
    }
  }

  /** Route guard hook — true when leaving would drop typed changes. */
  public hasUnsavedChanges(): boolean {
    return this.dirty() && !this.locked() && this.canWrite() && !this.saving();
  }

  /** Browser-level guard for tab close / reload. */
  @HostListener('window:beforeunload', ['$event'])
  protected onBeforeUnload(event: BeforeUnloadEvent): void {
    if (this.hasUnsavedChanges()) event.preventDefault();
  }

  /** Make an editable draft copy of the saved template and open it. */
  protected duplicateTemplate(): void {
    const t = this.template();
    if (!t || this.duplicating()) return;
    this.duplicating.set(true);
    this.saveError.set(null);
    this.api
      .duplicate(t.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (copy) => {
          this.duplicating.set(false);
          // The copy is a different template — leaving this one is fine
          // even with unsaved edits, the guard still asks first.
          void this.router.navigate(['/user/templates', copy.id]);
        },
        error: (err: HttpErrorResponse) => {
          this.duplicating.set(false);
          this.saveError.set(extractApiError(err) ?? 'Could not duplicate the template.');
        },
      });
  }

  private scheduleAutoSave(): void {
    // Any value-change flip marks the editor dirty — this hook is
    // wired from every sub-form's valueChanges subscription so it
    // covers WA / Email / SMS / FB / IG / Push edits uniformly.
    // Header-form edits go through a dedicated subscription in the
    // constructor.
    this.dirty.set(true);
    if (!this.template() || this.locked() || !this.canWrite()) return;
    this.clearAutoSave();
    this.autoSaveTimer = setTimeout(() => {
      this.autoSaveTimer = null;
      this.save({ auto: true });
    }, AUTO_SAVE_DELAY_MS);
  }

  private clearAutoSave(): void {
    if (this.autoSaveTimer) {
      clearTimeout(this.autoSaveTimer);
      this.autoSaveTimer = null;
    }
  }

  protected dismissToast(): void {
    this.toast.set(null);
  }

  // --- workflow header actions (Step 8) ------------------------------

  protected submitForReview(): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    this.transitioning.set('submit');
    this.api
      .submit(t.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (row) => this.applyTransition(row, 'Sent to your Admin / Owner for approval.'),
        error: (err: HttpErrorResponse) => this.applyTransitionError(err),
      });
  }

  protected publishTemplate(): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    this.transitioning.set('publish');
    // The backend `publish()` accepts both `approved → published` and
    // `draft → published` (when the caller holds `templates.publish`),
    // so Owner / Admin clicking the shortcut Publish button on a
    // still-draft template lands here just the same as clicking
    // Publish on an approved-by-someone-else template.
    this.api
      .publish(t.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (row) => this.applyTransition(row, 'Published — template is now live.'),
        error: (err: HttpErrorResponse) => this.applyTransitionError(err),
      });
  }

  protected archiveTemplate(): void {
    if (!this.template() || this.transitioning()) return;
    this.confirmArchiveOpen.set(true);
  }

  protected confirmArchive(): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    this.confirmArchiveOpen.set(false);
    this.transitioning.set('archive');
    this.api
      .archiveViaWorkflow(t.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (row) => this.applyTransition(row, 'Archived'),
        error: (err: HttpErrorResponse) => this.applyTransitionError(err),
      });
  }

  @ViewChild('headerSampleInput') private headerSampleInput?: ElementRef<HTMLInputElement>;

  /** Media header on the saved WhatsApp template (needs a sample file). */
  protected readonly mediaHeaderType = computed<'image' | 'video' | 'document' | null>(() => {
    const t = this.template();
    const h = t?.channel === 'whatsapp' ? t.whatsapp?.header_type : null;
    return h === 'image' || h === 'video' || h === 'document' ? h : null;
  });

  protected readonly submitToMetaHint = computed(() => {
    const kind = this.mediaHeaderType();
    return kind ? `You'll be asked for a sample ${kind} for Meta's review.` : '';
  });

  /** File types Meta accepts as a sample, per header format. */
  protected readonly headerSampleAccept = computed(() => {
    switch (this.mediaHeaderType()) {
      case 'image':
        return 'image/jpeg,image/png';
      case 'video':
        return 'video/mp4';
      case 'document':
        return 'application/pdf';
      default:
        return '';
    }
  });

  protected submitToMeta(): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    // Media headers need a sample — ask for the file first; the upload
    // continues in `onHeaderSamplePicked`.
    if (this.mediaHeaderType()) {
      this.pendingSampleAction = 'submit';
      this.headerSampleInput?.nativeElement.click();
      return;
    }
    this.sendToMeta(t.id);
  }

  /** Which action is waiting for the header sample file picker. */
  private pendingSampleAction: 'submit' | 'resubmit' = 'submit';

  protected onHeaderSamplePicked(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    const t = this.template();
    if (!file || !t || this.transitioning()) return;
    if (this.pendingSampleAction === 'resubmit') this.runSaveAndResubmit(file);
    else this.sendToMeta(t.id, file);
  }

  /** One click for a Meta-rejected template: save the fixes, move back
   *  to draft, publish and submit to WhatsApp again. */
  protected saveAndResubmit(): void {
    if (!this.template() || this.transitioning()) return;
    const subForm = this.activeSubForm();
    if (this.headerForm.invalid || subForm?.invalid) {
      this.reportInvalidFields();
      return;
    }
    if (this.mediaHeaderType()) {
      this.pendingSampleAction = 'resubmit';
      this.headerSampleInput?.nativeElement.click();
      return;
    }
    this.runSaveAndResubmit();
  }

  private runSaveAndResubmit(headerSample?: File): void {
    const t = this.template();
    if (!t) return;
    this.clearAutoSave();
    this.saveError.set(null);
    this.transitioning.set('resubmit');
    const saved$: Observable<TemplateRead> = this.dirty()
      ? this.api.update(t.id, this.toUpdatePayload(this.buildPayload()))
      : of(t);
    saved$
      .pipe(
        switchMap(() => this.api.resubmit(t.id)),
        switchMap(() => this.api.publish(t.id)),
        switchMap(() => this.api.submitExternal(t.id, headerSample)),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe({
        next: (row) => {
          this.dirty.set(false);
          this.rejectionReason.set(null);
          this.applyTransition(
            row,
            'Resubmitted to WhatsApp — Meta usually replies within minutes.',
          );
        },
        error: (err: HttpErrorResponse) => {
          this.applyTransitionError(err);
          // A step in the chain may already have succeeded — show the
          // real saved state rather than a half-updated screen.
          this.api
            .get(t.id)
            .pipe(takeUntilDestroyed(this.destroyRef))
            .subscribe({ next: (row) => this.hydrateFromRow(row), error: () => undefined });
        },
      });
  }

  private sendToMeta(id: string, headerSample?: File): void {
    this.transitioning.set('submit_external');
    this.api
      .submitExternal(id, headerSample)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (row) => this.applyTransition(row, 'Submitted to Meta'),
        error: (err: HttpErrorResponse) => this.applyTransitionError(err),
      });
  }

  /** Activation toggle handler. `active=false` blocks every send picker
   *  from choosing this template; `active=true` restores it. Idempotent
   *  server-side — a no-op call still returns the row cleanly. */
  protected toggleActive(active: boolean): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    this.transitioning.set(active ? 'activate' : 'deactivate');
    const call$ = active ? this.api.activate(t.id) : this.api.deactivate(t.id);
    call$.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: (row) =>
        this.applyTransition(
          row,
          active
            ? 'Template active — pickers can use it again.'
            : 'Template inactive — hidden from every send picker.',
        ),
      error: (err: HttpErrorResponse) => this.applyTransitionError(err),
    });
  }

  /** Step 14 — clear a Meta rejection so the operator can edit + resubmit. */
  protected resubmitTemplate(): void {
    const t = this.template();
    if (!t || this.transitioning()) return;
    this.transitioning.set('resubmit');
    this.api
      .resubmit(t.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (row) => {
          this.rejectionReason.set(null);
          this.applyTransition(row, 'Ready to edit — fix the issue and re-submit');
        },
        error: (err: HttpErrorResponse) => this.applyTransitionError(err),
      });
  }

  private loadExternalStatus(id: string): void {
    this.api
      .externalStatus(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (res) => this.rejectionReason.set(res.rejection_reason),
        error: () => {
          // Non-fatal — the rejection banner won't render but the
          // primary action (refresh / resubmit) already succeeded.
        },
      });
  }

  private applyTransition(row: TemplateRead, message: string): void {
    this.transitioning.set(null);
    this.template.set(row);
    // Same rule as on load (`locked()`), so an Owner who publishes keeps
    // editing rights, and a reject / request-changes reopens the form.
    this.applyLockState();
    if (this.locked()) this.clearAutoSave();
    this.toast.set(message);
  }

  private applyTransitionError(err: HttpErrorResponse): void {
    this.transitioning.set(null);
    this.saveError.set(extractApiError(err) ?? 'Could not complete the action.');
  }

  // --- modal / drawer triggers ---------------------------------------

  protected openReviewModal(): void {
    this.reviewModalOpen.set(true);
  }
  protected closeReviewModal(): void {
    this.reviewModalOpen.set(false);
  }
  protected onReviewSucceeded(row: TemplateRead): void {
    // Approve now auto-publishes (backend `workflow.approve()` jumps
    // ``in_review → published`` in one shot). Reject sends back to draft.
    // Toast copy per outcome so the reviewer understands what just landed.
    let msg: string;
    if (row.internal_status === 'published') {
      msg = 'Approved and published — template is now live.';
    } else if (row.internal_status === 'draft') {
      msg = 'Sent back to draft — author can edit and resubmit.';
    } else {
      msg = `Marked ${row.internal_status}`;
    }
    this.applyTransition(row, msg);
  }

  protected openTestSendModal(): void {
    this.testSendModalOpen.set(true);
  }
  protected closeTestSendModal(): void {
    this.testSendModalOpen.set(false);
  }

  protected openVersionsDrawer(): void {
    this.versionsDrawerOpen.set(true);
  }
  protected closeVersionsDrawer(): void {
    this.versionsDrawerOpen.set(false);
  }
  /** Restore saved a new version server-side — rebuild every form from
   *  the returned row so nothing half-restored or stale stays on screen. */
  protected onRestoredFromVersion(row: TemplateRead): void {
    this.clearAutoSave();
    this.transitioning.set(null);
    this.hydrateFromRow(row);
    this.toast.set(`Restored — now at v${row.current_version}`);
  }
}
