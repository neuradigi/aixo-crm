import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { toObservable, toSignal } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { catchError, forkJoin, of, switchMap } from 'rxjs';

import {
  CustomField,
  CustomFieldsApiService,
} from '../../../custom-fields/custom-fields-api.service';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { TemplateRead } from '../../../templates/templates-api.service';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';
import { PHONE_RECIPIENTS, SEND_CATEGORIES } from './editor-contract';
import { messageVariables, previewText } from './message-variables';
import { readSendState, sendIsValid } from './send-editor-shared';
import { SendTemplatePickerComponent } from './send-template-picker.component';

/** `{{1}}`, `{{ 2 }}` — Meta's numbered template slots. */
const NUMBERED_SLOT_RE = /\{\{\s*(\d+)\s*\}\}/g;

/** The slot dropdown's "type it yourself" choice. */
const CUSTOM_TEXT = '__custom__';

/** What the engine sends for an empty value with no fallback set. */
const DEFAULT_FALLBACK = 'Customer';

interface ProfileFields {
  contact: CustomField[];
  lead: CustomField[];
}

const NO_FIELDS: ProfileFields = { contact: [], lead: [] };

/**
 * `send.whatsapp` / `send.sms` — the engine's `SendWhatsAppConfig` /
 * `SendPhoneConfig`: a template of the step's channel, the contact's
 * phone or a custom one (trigger field or E.164 number), optional
 * category. A WhatsApp template's numbered slots (`{{1}}`) each get a
 * value in `variables` (a variable, or typed text) and an optional
 * `fallbacks` entry for when it comes out empty, with a live preview.
 */
@Component({
  selector: 'app-send-phone-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent, SendTemplatePickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './send-phone-editor.component.html',
})
export class SendPhoneEditorComponent {
  private readonly canvas = inject(CanvasStateService);
  private readonly customFieldsApi = inject(CustomFieldsApiService);

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly channel = computed<'whatsapp' | 'sms'>(() =>
    this.node().type === 'send.sms' ? 'sms' : 'whatsapp',
  );
  readonly categoryOptions = SEND_CATEGORIES;
  readonly recipientSelectOptions: MobileSelectOption[] = PHONE_RECIPIENTS.map((r) => ({
    value: r.value,
    label: r.label,
  }));
  readonly categorySelectOptions: MobileSelectOption[] = SEND_CATEGORIES.map((c) => ({
    value: c.value,
    label: c.label,
  }));

  readonly state = computed(() => readSendState(this.node()));
  readonly templateUnusable = signal(false);
  readonly pickedTemplate = signal<TemplateRead | null>(null);
  readonly defaultFallback = DEFAULT_FALLBACK;

  /** The org's visible contact / lead custom fields (WhatsApp only). */
  private readonly profileFields = toSignal(
    toObservable(this.channel).pipe(
      switchMap((channel) =>
        channel !== 'whatsapp'
          ? of(NO_FIELDS)
          : forkJoin({
              contact: this.customFieldsApi.list('contact', false),
              lead: this.customFieldsApi.list('lead', false),
            }).pipe(catchError(() => of(NO_FIELDS))),
      ),
    ),
    { initialValue: NO_FIELDS },
  );

  readonly variables = computed(() => {
    const fields = this.profileFields();
    return messageVariables(this.canvas.triggerEventType(), fields.contact, fields.lead);
  });

  readonly slotOptions = computed<MobileSelectOption[]>(() => [
    ...this.variables().map((v) => ({ value: `{{${v.path}}}`, label: v.label, group: v.group })),
    { value: CUSTOM_TEXT, label: 'Type your own text…', group: 'Other' },
  ]);

  /** The picked WhatsApp template's numbered slots, in order (`['1', '2']`). */
  readonly slots = computed<string[]>(() => {
    const body = this.channel() === 'whatsapp' ? this.pickedTemplate()?.body_text : null;
    if (!body) return [];
    const found = new Set([...body.matchAll(NUMBERED_SLOT_RE)].map((m) => m[1]));
    return [...found].sort((a, b) => Number(a) - Number(b));
  });

  private readonly slotValues = computed(() => this.configMap('variables'));
  private readonly slotFallbacks = computed(() => this.configMap('fallbacks'));

  /** Slots switched to "type your own text" that have no text yet. */
  private readonly typingSlots = signal<ReadonlySet<string>>(new Set());

  readonly slotsFilled = computed(() => this.slots().every((s) => this.slotValue(s).trim()));

  /** The template as one person would get it, with sample values. */
  readonly preview = computed(() => {
    const body = this.pickedTemplate()?.body_text ?? '';
    const vars = this.variables();
    return body.replace(NUMBERED_SLOT_RE, (whole, slot: string) => {
      const value = previewText(this.slotValue(slot), vars).trim();
      return value || whole;
    });
  });

  constructor() {
    effect(() =>
      this.validityChange.emit(
        sendIsValid(this.state()) && !this.templateUnusable() && this.slotsFilled(),
      ),
    );
  }

  slotLabel(slot: string): string {
    return `{{${slot}}}`;
  }

  slotValue(slot: string): string {
    return this.slotValues()[slot] ?? '';
  }

  fallbackValue(slot: string): string {
    return this.slotFallbacks()[slot] ?? '';
  }

  /** The dropdown's choice for a slot: its variable, or "type your own". */
  slotChoice(slot: string): string {
    const value = this.slotValue(slot);
    if (this.typingSlots().has(slot)) return CUSTOM_TEXT;
    if (!value) return '';
    return this.slotOptions().some((o) => o.value === value) ? value : CUSTOM_TEXT;
  }

  isTyping(slot: string): boolean {
    return this.slotChoice(slot) === CUSTOM_TEXT;
  }

  onTemplateChange(value: string): void {
    this.typingSlots.set(new Set());
    this.configChange.emit({
      template_id: value || undefined,
      variables: undefined,
      fallbacks: undefined,
    });
  }

  /** A variable replaces the slot's value; "type your own" starts it
   *  empty unless it already holds typed text. */
  onSlotPick(slot: string, choice: string): void {
    const wasTyping = this.isTyping(slot);
    const typing = new Set(this.typingSlots());
    if (choice === CUSTOM_TEXT) typing.add(slot);
    else typing.delete(slot);
    this.typingSlots.set(typing);
    if (choice !== CUSTOM_TEXT) this.onSlotChange(slot, choice);
    else if (!wasTyping) this.onSlotChange(slot, '');
  }

  onSlotChange(slot: string, value: string): void {
    this.configChange.emit({ variables: { ...this.slotValues(), [slot]: value } });
  }

  onFallbackChange(slot: string, value: string): void {
    this.configChange.emit({ fallbacks: { ...this.slotFallbacks(), [slot]: value } });
  }

  onRecipientChange(value: string): void {
    this.configChange.emit({ recipient: value || undefined });
  }
  onCustomChange(value: string): void {
    this.configChange.emit({ recipient_custom: value || undefined });
  }
  onCategoryChange(value: string): void {
    this.configChange.emit({ category: value });
  }

  private configMap(key: string): Record<string, string> {
    const raw = this.node().config?.[key];
    return raw && typeof raw === 'object' && !Array.isArray(raw)
      ? (raw as Record<string, string>)
      : {};
  }
}
