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
import { FormsModule } from '@angular/forms';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { TemplateRead } from '../../../templates/templates-api.service';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';
import { VariablePickerComponent } from '../variable-picker.component';
import { PHONE_RECIPIENTS, SEND_CATEGORIES } from './editor-contract';
import { readSendState, sendIsValid } from './send-editor-shared';
import { SendTemplatePickerComponent } from './send-template-picker.component';

/** `{{1}}`, `{{ 2 }}` — Meta's numbered template slots. */
const NUMBERED_SLOT_RE = /\{\{\s*(\d+)\s*\}\}/g;

/**
 * `send.whatsapp` / `send.sms` — the engine's `SendWhatsAppConfig` /
 * `SendPhoneConfig`: a template of the step's channel, the contact's
 * phone or a custom one (trigger field or E.164 number), optional
 * category. A WhatsApp template's numbered slots (`{{1}}`) each get a
 * value in `variables` — text, run variables, or both.
 */
@Component({
  selector: 'app-send-phone-editor',
  standalone: true,
  imports: [
    FormsModule,
    MobileSelectComponent,
    SendTemplatePickerComponent,
    VariablePickerComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './send-phone-editor.component.html',
})
export class SendPhoneEditorComponent {
  private readonly canvas = inject(CanvasStateService);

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
  readonly eventType = computed(() => this.canvas.triggerEventType());

  /** The picked WhatsApp template's numbered slots, in order (`['1', '2']`). */
  readonly slots = computed<string[]>(() => {
    const body = this.channel() === 'whatsapp' ? this.pickedTemplate()?.body_text : null;
    if (!body) return [];
    const found = new Set([...body.matchAll(NUMBERED_SLOT_RE)].map((m) => m[1]));
    return [...found].sort((a, b) => Number(a) - Number(b));
  });

  private readonly slotValues = computed<Record<string, string>>(() => {
    const raw = this.node().config?.['variables'];
    return raw && typeof raw === 'object' && !Array.isArray(raw)
      ? (raw as Record<string, string>)
      : {};
  });

  readonly slotsFilled = computed(() => this.slots().every((s) => this.slotValue(s).trim()));

  /** Kept out of the template — `{{` there would be read as interpolation. */
  readonly slotPlaceholder = 'Text or {{contact.first_name}}';

  /** The slot the variable list inserts into: the last one clicked. */
  readonly activeSlot = signal('');
  private activeInput: HTMLInputElement | null = null;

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

  onTemplateChange(value: string): void {
    this.activeSlot.set('');
    this.activeInput = null;
    this.configChange.emit({ template_id: value || undefined, variables: undefined });
  }
  onSlotChange(slot: string, value: string): void {
    this.configChange.emit({ variables: { ...this.slotValues(), [slot]: value } });
  }
  onSlotFocus(slot: string, el: HTMLInputElement): void {
    this.activeSlot.set(slot);
    this.activeInput = el;
  }

  /** Put a `{{path}}` token at the caret of the last-clicked slot
   *  (the first slot when none was clicked yet). */
  insertVariable(token: string): void {
    const slot = this.activeSlot() || this.slots()[0];
    if (!slot) return;
    const current = this.slotValue(slot);
    const el = slot === this.activeSlot() ? this.activeInput : null;
    const start = el?.selectionStart ?? current.length;
    const end = el?.selectionEnd ?? current.length;
    this.onSlotChange(slot, current.slice(0, start) + token + current.slice(end));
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
}
