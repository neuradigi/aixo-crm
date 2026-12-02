import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { ActionTypesStore } from '../action-types.store';
import { CanvasNode } from '../canvas-state.service';

/** Engine bounds (`CallWebhookConfig` / `WebhookHeader`). */
const MAX_HEADERS = 20;
const DEFAULT_STATUSES = [200, 201, 202, 204];
const HEADER_NAME = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const FORBIDDEN_HEADERS = new Set(['host', 'content-length', 'transfer-encoding', 'connection']);

const ON_FAILURE_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'skip', label: 'Skip the step, carry on' },
  { value: 'error', label: 'Stop the run with an error' },
];

/** One saved header row; a key is left out while it's empty. */
interface HeaderRow {
  name?: string;
  value?: string;
}

/**
 * `flow_control.call_webhook` — the engine's `CallWebhookConfig` (D15):
 * POST the body (variables filled in) to an https URL with up to 20
 * headers; a reply outside the expected codes skips the step or stops
 * the run. Without `workflows.webhooks` the URL and header values come
 * back hidden, so the step is shown read-only.
 */
@Component({
  selector: 'app-webhook-editor',
  standalone: true,
  imports: [FormsModule, LucideAngularModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './webhook-editor.component.html',
})
export class WebhookEditorComponent {
  private readonly actionTypes = inject(ActionTypesStore);

  readonly onFailureOptions = ON_FAILURE_OPTIONS;
  readonly maxHeaders = MAX_HEADERS;

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  // Bound via `[placeholder]` so Angular doesn't read the `{{…}}` in it.
  readonly bodyPlaceholder = '{"contact_id": "{{contact.id}}", "email": "{{contact.email}}"}';

  /** The caller can't see or change this step's URL / header values. */
  readonly hidden = computed(() => this.actionTypes.notPermitted(this.node().type));

  readonly url = computed<string>(() => (this.node().config?.['url'] as string) ?? '');
  readonly method = computed<string>(() => (this.node().config?.['method'] as string) ?? 'POST');
  readonly body = computed<string>(() => (this.node().config?.['body_template'] as string) ?? '');
  readonly headers = computed<HeaderRow[]>(() => {
    const raw = this.node().config?.['headers'];
    return Array.isArray(raw)
      ? raw.filter((row): row is HeaderRow => typeof row === 'object' && row !== null)
      : [];
  });
  readonly headerNames = computed(() =>
    this.headers()
      .map((row) => row.name)
      .filter(Boolean)
      .join(', '),
  );
  readonly statuses = computed<number[]>(() => {
    const raw = this.node().config?.['expected_status_codes'];
    return Array.isArray(raw) ? raw.filter((c): c is number => typeof c === 'number') : [];
  });
  readonly statusText = computed(() =>
    (this.statuses().length > 0 ? this.statuses() : DEFAULT_STATUSES).join(', '),
  );
  readonly onFailure = computed<string>(
    () => (this.node().config?.['on_failure'] as string) ?? 'skip',
  );

  readonly problem = computed<string | null>(() => {
    if (this.hidden()) return null;
    if (this.method() !== 'POST')
      return `Webhooks are sent as POST; this step was saved as ${this.method()}.`;
    if (!/^https:\/\/\S+$/i.test(this.url().trim())) return 'Enter an https:// URL.';
    const seen = new Set<string>();
    for (const [i, row] of this.headers().entries()) {
      const name = (row.name ?? '').trim();
      if (!name || !HEADER_NAME.test(name)) return `Header ${i + 1}: enter a name without spaces.`;
      const lowered = name.toLowerCase();
      if (FORBIDDEN_HEADERS.has(lowered) || lowered.startsWith('proxy-')) {
        return `Header ${i + 1}: ${name} can't be set.`;
      }
      if (seen.has(lowered)) return `Header ${i + 1}: ${name} is set twice.`;
      seen.add(lowered);
      if (!row.value) return `Header ${i + 1}: enter its value.`;
    }
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onUrlChange(value: string): void {
    this.configChange.emit({ url: value.trim() || undefined });
  }
  usePost(): void {
    this.configChange.emit({ method: undefined });
  }
  onBodyChange(value: string): void {
    this.configChange.emit({ body_template: value || undefined });
  }
  onFailureChange(value: string): void {
    this.configChange.emit({ on_failure: value });
  }
  onStatusesChange(value: string): void {
    const codes = [
      ...new Set(
        value
          .split(/[\s,]+/)
          .map(Number)
          .filter((code) => Number.isInteger(code) && code >= 100 && code <= 599),
      ),
    ];
    this.configChange.emit({ expected_status_codes: codes.length > 0 ? codes : undefined });
  }

  addHeader(): void {
    if (this.headers().length >= MAX_HEADERS) return;
    this.configChange.emit({ headers: [...this.headers(), {}] });
  }
  removeHeader(index: number): void {
    const rows = this.headers().filter((_, i) => i !== index);
    this.configChange.emit({ headers: rows.length > 0 ? rows : undefined });
  }
  onHeaderChange(index: number, key: 'name' | 'value', value: string): void {
    this.configChange.emit({
      headers: this.headers().map((row, i) => {
        if (i !== index) return row;
        const next: HeaderRow = { ...row, [key]: key === 'name' ? value.trim() : value };
        if (!next[key]) delete next[key];
        return next;
      }),
    });
  }
}
