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

import { MobileSelectComponent } from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';
import { EMAIL_RECIPIENTS, SEND_CATEGORIES } from './editor-contract';
import { readSendState, sendIsValid } from './send-editor-shared';
import { SendTemplatePickerComponent } from './send-template-picker.component';

/** `send.email` — the engine's `SendEmailConfig`: template, recipient,
 *  optional category. */
@Component({
  selector: 'app-send-email-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent, SendTemplatePickerComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './send-email-editor.component.html',
})
export class SendEmailEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly recipientOptions = EMAIL_RECIPIENTS;
  readonly categoryOptions = SEND_CATEGORIES;

  readonly state = computed(() => readSendState(this.node()));
  readonly templateUnusable = signal(false);

  readonly recipientOptionsForSelect = computed(() => [
    { value: '', label: '— pick a recipient —' },
    ...this.recipientOptions.map((r) => ({ value: r.value, label: r.label })),
  ]);

  readonly categoryOptionsForSelect = this.categoryOptions.map((c) => ({
    value: c.value,
    label: c.label,
  }));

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
