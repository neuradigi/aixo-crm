import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  input,
  output,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';
import { PHONE_RECIPIENTS, SEND_CATEGORIES } from './editor-contract';
import { readSendState, sendIsValid } from './send-editor-shared';
import { SendTemplatePickerComponent } from './send-template-picker.component';

/**
 * `send.whatsapp` / `send.sms` — the engine's `SendPhoneConfig`: a
 * template of the step's channel, the contact's phone or a custom one
 * (trigger field or E.164 number), optional category.
 */
@Component({
  selector: 'app-send-phone-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent, SendTemplatePickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './send-phone-editor.component.html',
})
export class SendPhoneEditorComponent {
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

  constructor() {
    effect(() => this.validityChange.emit(sendIsValid(this.state()) && !this.templateUnusable()));
  }

  onTemplateChange(value: string): void {
    this.configChange.emit({ template_id: value || undefined });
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
