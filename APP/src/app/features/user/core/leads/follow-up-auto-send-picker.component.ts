import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  input,
  model,
  output,
  signal,
  untracked,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';
import { catchError, of } from 'rxjs';

import { Contact } from '../contacts/contacts-api.service';
import { MobileDateTimeComponent } from '../shared/forms/mobile-datetime.component';
import { MobileSelectComponent, MobileSelectOption } from '../shared/forms/mobile-select.component';
import {
  TemplateCategory,
  TemplateRead,
  TemplatesApiService,
} from '../templates/templates-api.service';
import { AutoSendPreview, AutoSendSummary, LeadsApiService } from './leads-api.service';

export type AutoSendChannel = 'whatsapp' | 'email';

/** What the Update Status modal sends with the follow-up. */
export interface AutoSendChoice {
  templateId: string;
  replace: boolean;
  /** ISO send time, or null to send at the follow-up time. */
  sendAt: string | null;
  /** Something is still to choose — Replace / Keep for the person's
   *  existing auto-message, or the send time — so the modal blocks Save. */
  needsInput: boolean;
}

type SendWhen = 'follow_up' | 'custom';

const TEMPLATE_LIMIT = 200;
const SEND_WHEN_OPTIONS: MobileSelectOption[] = [
  { value: 'follow_up', label: 'At the follow-up time' },
  { value: 'custom', label: 'At a different time' },
];
const CATEGORY_LABEL: Record<TemplateCategory, string> = {
  marketing: 'Marketing',
  transactional: 'Transactional',
  service: 'Service',
};

/** "Marketing · en · Hi {{contact.first_name}}, your visit…" — the hint
 *  line under a template's name: category, language, and the subject
 *  (email) or the body's first non-blank line. */
function describeTemplate(t: TemplateRead): string {
  const opening =
    (t.subject || t.body_text)
      .split('\n')
      .map((line) => line.trim())
      .find((line) => line) ?? '';
  return [CATEGORY_LABEL[t.category], t.language, opening].filter(Boolean).join(' · ');
}

/**
 * "Auto-send template (optional)" for a WhatsApp / Email follow-up in the
 * Update Status modal: lists only templates that can actually be sent,
 * lets the user send at the follow-up time or a time of their own,
 * previews the chosen one filled with this lead's details (email HTML
 * inside a sandboxed iframe), says
 * when it will go, and — when this person already has an auto-message
 * scheduled — asks Replace or Keep before Save.
 */
@Component({
  selector: 'app-follow-up-auto-send-picker',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [LucideAngularModule, MobileDateTimeComponent, MobileSelectComponent],
  template: `
    <div class="rounded-lg border border-subtle bg-surface-2/40 p-3">
      <div class="flex items-center gap-1.5">
        <lucide-icon name="send" class="h-3.5 w-3.5 text-muted" />
        <span class="text-xs font-medium text-default">Auto-send template</span>
        <span class="text-xs text-faint">(optional)</span>
      </div>

      @if (blockedReason(); as reason) {
        <p class="mt-2 text-xs text-muted">{{ reason }}</p>
        @if (missingAddress(); as field) {
          @if (addressLocked()) {
            <a href="/user/contacts" class="mt-2 inline-block text-xs text-accent underline">
              Edit the contact on the contacts page
            </a>
          } @else {
            <button
              type="button"
              class="btn btn-secondary btn-sm mt-2"
              (click)="addAddress.emit(field)"
            >
              {{ field === 'phone' ? 'Add a phone number' : 'Add an email address' }}
            </button>
          }
        }
      } @else if (allHidden()) {
        <p class="mt-2 text-xs text-muted">
          None of your {{ channelLabel() }} templates can be sent automatically — each has fields
          auto-send can't fill in.
        </p>
      } @else {
        <crm-mobile-select
          class="mt-1.5 block"
          [options]="options()"
          [value]="templateId()"
          [searchable]="true"
          searchPlaceholder="Search templates…"
          [placeholder]="placeholder()"
          ariaLabel="Auto-send template"
          (valueChange)="onPick($event)"
        />
        @if (hiddenNote(); as note) {
          <p class="mt-1 flex items-start gap-1 text-[11px] text-faint">
            <lucide-icon name="info" class="mt-px h-3 w-3 shrink-0" />
            <span>{{ note }}</span>
          </p>
        }

        @if (selected()) {
          <div class="mt-2 grid gap-2 sm:grid-cols-2">
            <div>
              <span class="text-[11px] font-medium text-muted">When to send</span>
              <crm-mobile-select
                class="mt-1 block"
                [options]="sendWhenOptions"
                [value]="sendWhen()"
                ariaLabel="When to send"
                (valueChange)="onSendWhen($event)"
              />
            </div>
            @if (sendWhen() === 'custom') {
              <div>
                <span class="text-[11px] font-medium text-muted">Send at</span>
                <crm-mobile-datetime
                  class="mt-1 block"
                  [value]="customAt()"
                  [min]="minAt()"
                  placeholder="Pick date & time"
                  (valueChange)="onCustomAt($event)"
                />
              </div>
            }
          </div>

          <p class="mt-2 text-[11px] font-medium text-muted">{{ previewCaption() }}</p>
          <div class="mt-1 overflow-hidden rounded-md border border-subtle bg-surface">
            @if (previewLoading()) {
              <p class="px-3 py-2 text-xs text-faint">Loading preview…</p>
            } @else {
              @if (shownSubject(); as subject) {
                <p class="border-b border-subtle px-3 py-1.5 text-xs text-default">
                  <span class="text-faint">Subject:</span> {{ subject }}
                </p>
              }
              @if (shownHtml(); as html) {
                <iframe
                  class="block h-40 w-full bg-white"
                  sandbox=""
                  title="Email preview"
                  [srcdoc]="html"
                ></iframe>
              } @else {
                <p
                  class="max-h-40 overflow-y-auto whitespace-pre-wrap px-3 py-2 text-xs text-default"
                >
                  {{ shownText() }}
                </p>
              }
            }
          </div>
          @if (filled()?.problem; as problem) {
            <p class="mt-1.5 text-xs text-amber-600 dark:text-amber-400">{{ problem }}</p>
          }
          @if (sendAtLabel(); as when) {
            <p class="mt-1.5 flex items-start gap-1 text-xs text-muted">
              <lucide-icon name="clock" class="mt-0.5 h-3 w-3 shrink-0" />
              <span>
                Scheduled when you save · sends <span class="text-default">{{ when }}</span>
                @if (sendWhen() === 'follow_up') {
                  (moves with the follow-up if it's rescheduled)
                }
              </span>
            </p>
          } @else {
            <p class="mt-1.5 text-xs text-muted">Pick when to send the message.</p>
          }
        } @else {
          <p class="mt-1.5 text-xs text-muted">
            Pick a template to send it automatically at the follow-up time.
          </p>
        }

        @if (selected() && pending(); as existing) {
          <div
            class="mt-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-default"
          >
            @if (replaceChosen()) {
              <p>
                Will replace “{{ existing.template_name }}” scheduled for
                {{ formatWhen(existing.due_at) }}.
              </p>
            } @else {
              <p>
                This person already has “{{ existing.template_name }}” scheduled for
                {{ formatWhen(existing.due_at) }}.
              </p>
              <div class="mt-2 flex gap-2">
                <button type="button" class="btn btn-secondary btn-sm" (click)="keepExisting()">
                  Keep existing
                </button>
                <button type="button" class="btn btn-primary btn-sm" (click)="replaceExisting()">
                  Replace it
                </button>
              </div>
            }
          </div>
        }
      }

      @if (serverError(); as err) {
        <p class="mt-2 text-xs text-red-500">{{ err }}</p>
      }
    </div>
  `,
})
export class FollowUpAutoSendPickerComponent {
  readonly leadId = input.required<string>();
  readonly contact = input<Contact | null>(null);
  /** The contact's phone / email as currently in the form — the save
   *  applies contact edits before scheduling, so these decide whether
   *  there is an address. `null` falls back to the saved contact. */
  readonly phone = input<string | null>(null);
  readonly email = input<string | null>(null);
  /** The contact's fields can't be edited here (shared with other
   *  leads) — offer the contacts page instead of `addAddress`. */
  readonly addressLocked = input(false);
  /** "Add a phone number / email" — the modal opens its Contact fields. */
  readonly addAddress = output<'phone' | 'email'>();
  readonly channel = input<AutoSendChannel | null>(null);
  /** The follow-up time as the date picker emits it (local, no zone). */
  readonly dueAt = input<string>('');
  /** Auto-send error from the last save, shown under the picker. */
  readonly serverError = input<string | null>(null);
  /** Earliest pickable own send time (same shape as `dueAt`). */
  readonly minAt = input<string>('');
  readonly choice = model<AutoSendChoice | null>(null);

  private readonly templatesApi = inject(TemplatesApiService);
  private readonly leadsApi = inject(LeadsApiService);
  private readonly destroyRef = inject(DestroyRef);

  protected readonly templateId = signal('');
  protected readonly replaceChosen = signal(false);
  protected readonly sendWhen = signal<SendWhen>('follow_up');
  /** Own send time as the date picker emits it (local, no zone). */
  protected readonly customAt = signal('');
  protected readonly sendWhenOptions = SEND_WHEN_OPTIONS;
  protected readonly loading = signal(false);
  protected readonly pending = signal<AutoSendSummary | null>(null);
  /** Filled previews by template id; `error` falls back to the raw template. */
  private readonly previews = signal<Record<string, AutoSendPreview | 'error'>>({});
  private readonly templatesByChannel = signal<Partial<Record<AutoSendChannel, TemplateRead[]>>>(
    {},
  );

  protected readonly templates = computed<TemplateRead[]>(() => {
    const ch = this.channel();
    return ch ? (this.templatesByChannel()[ch] ?? []) : [];
  });

  /** Templates auto-send can fill on its own; the server works it out
   *  per template, and anything not confirmed ready stays hidden. */
  protected readonly sendable = computed<TemplateRead[]>(() =>
    this.templates().filter((t) => t.auto_send_ready === true),
  );
  private readonly hiddenCount = computed(() => this.templates().length - this.sendable().length);
  protected readonly hiddenNote = computed<string | null>(() => {
    const n = this.hiddenCount();
    if (n === 0) return null;
    return n === 1
      ? "1 template hidden — it has fields auto-send can't fill in."
      : `${n} templates hidden — they have fields auto-send can't fill in.`;
  });
  protected readonly allHidden = computed(
    () => !this.loading() && this.templates().length > 0 && this.sendable().length === 0,
  );
  protected readonly channelLabel = computed(() =>
    this.channel() === 'email' ? 'email' : 'WhatsApp',
  );

  protected readonly options = computed<MobileSelectOption[]>(() => [
    { value: '', label: "Don't send automatically" },
    ...this.sendable().map((t) => ({
      value: t.id,
      label: t.name,
      description: describeTemplate(t),
    })),
  ]);

  protected readonly placeholder = computed(() =>
    this.loading() ? 'Loading templates…' : 'Choose a template',
  );

  protected readonly selected = computed<TemplateRead | null>(
    () => this.sendable().find((t) => t.id === this.templateId()) ?? null,
  );

  /** The chosen template filled with this lead's details, once loaded. */
  protected readonly filled = computed<AutoSendPreview | null>(() => {
    const p = this.previews()[this.templateId()];
    return p && p !== 'error' ? p : null;
  });
  protected readonly previewLoading = computed(
    () => !!this.templateId() && this.previews()[this.templateId()] === undefined,
  );
  protected readonly previewCaption = computed(() => {
    if (this.previews()[this.templateId()] === 'error') {
      return "Preview — couldn't fill in this lead's details, showing the template as written";
    }
    const name = this.contact()?.full_name;
    return name ? `Preview — what ${name} will receive` : 'Preview';
  });
  protected readonly shownSubject = computed<string | null>(() =>
    this.channel() === 'email'
      ? (this.filled()?.subject ?? this.selected()?.subject ?? null)
      : null,
  );
  protected readonly shownHtml = computed<string | null>(() => {
    const p = this.filled();
    if (p) return p.body_html;
    return this.channel() === 'email' ? (this.selected()?.body_html ?? null) : null;
  });
  protected readonly shownText = computed(
    () => this.filled()?.body_text ?? this.selected()?.body_text ?? '',
  );

  /** The address this channel needs that the contact (as in the form)
   *  doesn't have. */
  protected readonly missingAddress = computed<'phone' | 'email' | null>(() => {
    const c = this.contact();
    const ch = this.channel();
    if (!c || !ch || c.anonymised_at) return null;
    if (ch === 'whatsapp') return (this.phone() ?? c.phone)?.trim() ? null : 'phone';
    return (this.email() ?? c.email)?.trim() ? null : 'email';
  });

  /** Why nothing can be auto-sent to this contact on this channel. */
  protected readonly blockedReason = computed<string | null>(() => {
    const c = this.contact();
    const ch = this.channel();
    if (!c || !ch) return null;
    if (c.anonymised_at) return 'This contact was anonymised and can no longer be messaged.';
    if (ch === 'whatsapp') {
      if (this.missingAddress() === 'phone') {
        return 'Add a phone number to the contact to send WhatsApp automatically.';
      }
      if (c.whatsapp_opt_in_status === 'opted_out') {
        return 'This contact has opted out of WhatsApp.';
      }
    } else {
      if (this.missingAddress() === 'email') {
        return 'Add an email address to the contact to send email automatically.';
      }
      if (c.email_opt_in_status === 'opted_out') return 'This contact has opted out of email.';
    }
    return null;
  });

  /** When the message will go, as the user sees it. */
  protected readonly sendAtLabel = computed<string | null>(() => {
    const at = this.sendWhen() === 'custom' ? this.customAt() : this.dueAt();
    return at ? this.formatWhen(at) || null : null;
  });

  constructor() {
    // Templates for the follow-up's channel, fetched once per channel.
    effect(() => {
      const ch = this.channel();
      if (ch && !untracked(() => this.templatesByChannel()[ch])) this.loadTemplates(ch);
    });

    // A different channel means the picked template no longer applies.
    effect(() => {
      this.channel();
      untracked(() => this.reset());
    });

    // Typing or clearing the phone / email in the form can block or
    // unblock the send — re-tell the modal.
    effect(() => {
      this.blockedReason();
      untracked(() => this.emit());
    });

    // The person's existing scheduled auto-message, if any.
    effect(() => {
      const id = this.leadId();
      untracked(() =>
        this.leadsApi
          .getPendingAutoSend(id)
          .pipe(
            catchError(() => of(null)),
            takeUntilDestroyed(this.destroyRef),
          )
          .subscribe((pending) => {
            this.pending.set(pending);
            this.emit();
          }),
      );
    });
  }

  protected onPick(id: string): void {
    this.templateId.set(id);
    this.replaceChosen.set(false);
    this.emit();
    if (id && this.previews()[id] === undefined) this.loadPreview(id);
  }

  protected onSendWhen(value: string): void {
    const when: SendWhen = value === 'custom' ? 'custom' : 'follow_up';
    this.sendWhen.set(when);
    // Start the own time at the follow-up time — usually a small nudge away.
    if (when === 'custom' && !this.customAt()) this.customAt.set(this.dueAt());
    this.emit();
  }

  protected onCustomAt(value: string): void {
    this.customAt.set(value);
    this.emit();
  }

  protected keepExisting(): void {
    this.onPick('');
  }

  protected replaceExisting(): void {
    this.replaceChosen.set(true);
    this.emit();
  }

  protected formatWhen(value: string | null): string {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleString(undefined, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  private reset(): void {
    this.templateId.set('');
    this.replaceChosen.set(false);
    this.sendWhen.set('follow_up');
    this.customAt.set('');
    this.emit();
  }

  private emit(): void {
    const id = this.templateId();
    if (!id || this.blockedReason()) {
      this.choice.set(null);
      return;
    }
    const hasPending = this.pending() !== null;
    const custom = this.sendWhen() === 'custom';
    const at = custom && this.customAt() ? new Date(this.customAt()) : null;
    const sendAt = at && !Number.isNaN(at.getTime()) ? at.toISOString() : null;
    this.choice.set({
      templateId: id,
      replace: hasPending && this.replaceChosen(),
      sendAt,
      needsInput: (hasPending && !this.replaceChosen()) || (custom && sendAt === null),
    });
  }

  private loadPreview(templateId: string): void {
    this.leadsApi
      .previewAutoSend(this.leadId(), templateId)
      .pipe(
        catchError(() => of('error' as const)),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((preview) => this.previews.update((all) => ({ ...all, [templateId]: preview })));
  }

  private loadTemplates(channel: AutoSendChannel): void {
    this.loading.set(true);
    this.templatesApi
      .list({
        channel,
        internal_status: 'published',
        is_active: true,
        ...(channel === 'whatsapp' ? { external_status: 'approved' as const } : {}),
        sort: 'name',
        limit: TEMPLATE_LIMIT,
      })
      .pipe(
        catchError(() => of({ items: [] as TemplateRead[] })),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((resp) => {
        this.templatesByChannel.update((all) => ({ ...all, [channel]: resp.items }));
        this.loading.set(false);
      });
  }
}
