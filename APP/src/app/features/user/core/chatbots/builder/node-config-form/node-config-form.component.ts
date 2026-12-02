import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  OnChanges,
  Output,
  inject,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { BotVariable } from '../../../shared/variable-picker/variable-picker-api.service';
import { VariablePickerComponent } from '../../../shared/variable-picker/variable-picker.component';
import { BotRefOptionsService } from '../bot-ref-options.service';
import { CanvasStateService } from '../canvas-state.service';
import { FieldSchema, RefSource } from '../node-type-registry';
import { ListSectionsEditorComponent } from './list-sections-editor.component';
import { MediaUploadFieldComponent } from './media-upload-field.component';

/**
 * Schema-driven per-node config form. Each node type declares its
 * fields in the registry (`configSchema`) and this component renders
 * them uniformly — no hand-written form per node type.
 *
 * Emits `(patch)` with a *nested* config object shaped like the
 * node's `config`. The parent (builder page) merges it in via
 * `canvas.updateNodeConfig`.
 *
 * Nested keys use dot notation (`condition.left.path`) — the read /
 * write helpers walk the object so nested defaults survive.
 */
interface ButtonRow {
  id: string;
  title: string;
}

interface KeyValueRow {
  k: string;
  v: string;
}

type DurationUnit = 'minutes' | 'hours' | 'days';

const UNIT_SECONDS: Record<DurationUnit, number> = { minutes: 60, hours: 3600, days: 86400 };

const BYTES_PER_MB = 1024 * 1024;

/** `{{1}}`, `{{ 2 }}` — Meta's positional template slots. */
const POSITIONAL_SLOT_RE = /\{\{\s*(\d+)\s*\}\}/g;
/** `{{contact.first_name}}` — CRM named variables, resolved on send. */
const NAMED_VAR_RE = /\{\{\s*[a-z_]+\.[a-z0-9_.]+\s*\}\}/i;

@Component({
  selector: 'app-node-config-form',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    LucideAngularModule,
    MobileSelectComponent,
    VariablePickerComponent,
    ListSectionsEditorComponent,
    MediaUploadFieldComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './node-config-form.component.html',
})
export class NodeConfigFormComponent implements OnChanges {
  private readonly refOptionsService = inject(BotRefOptionsService);
  private readonly canvas = inject(CanvasStateService);
  @Input({ required: true }) schema: readonly FieldSchema[] = [];
  @Input({ required: true }) config: Record<string, unknown> = {};
  /** When set, `button_list` rows render an inline output port on
   *  the right of the row so operators can wire each button to its
   *  own downstream. Matches Pabbly's inline-port pattern. */
  @Input() nodeId: string | null = null;
  /** Highlight the port whose label matches this — used to show
   *  which port is currently "pending" a connection completion. */
  @Input() pendingPortLabel: string | null = null;
  /** Whether the node this form belongs to is the current
   *  `pendingSourceId` — used with `pendingPortLabel` to highlight. */
  @Input() nodeIsPending = false;
  /** Per-graph session variables — the paths of `answers.<node_id>` from
   *  every Ask-* / Set-Custom-Field node upstream in the current bot.
   *  Injected by the builder page so the variable picker can offer them
   *  alongside the org-wide Contact / Lead / Runtime scopes. */
  @Input() sessionVariables: BotVariable[] = [];

  @Output() readonly patch = new EventEmitter<Record<string, unknown>>();
  @Output() readonly portClick = new EventEmitter<{ label: string; event: Event }>();
  /** A button / list row was removed — the canvas drops its edge. */
  @Output() readonly portRemoved = new EventEmitter<string>();

  readonly durationUnits = [
    { value: 'minutes', label: 'Minutes' },
    { value: 'hours', label: 'Hours' },
    { value: 'days', label: 'Days' },
  ];

  /** Load the option lists this node's picker fields need, and drop
   *  key/value drafts the config no longer matches (undo, history). */
  ngOnChanges(): void {
    for (const field of this.schema) {
      if (field.type === 'ref' && field.ref) this.refOptionsService.ensure(field.ref);
    }
    const drafts = this.kvDrafts();
    const stale = Object.keys(drafts).filter(
      (key) =>
        JSON.stringify(this.kvObject(drafts[key])) !== JSON.stringify(this.getValue(key) ?? {}),
    );
    if (stale.length) {
      this.kvDrafts.update((d) => {
        const next = { ...d };
        for (const key of stale) delete next[key];
        return next;
      });
    }
  }

  /** Memoised per field so the picker gets a stable array between
   *  change-detection passes (a fresh array would reset its search). */
  private readonly refOptionCache = new Map<string, { sig: string; opts: MobileSelectOption[] }>();

  /** Options for a `ref` picker: the empty choice, the loaded list, and
   *  — if the stored value isn't in it (deleted / no access) — a
   *  placeholder row so the current value is still visible. */
  refOptions(field: FieldSchema): MobileSelectOption[] {
    const source = field.ref as RefSource;
    const state = this.refOptionsService.state(source)();
    const value = this.getText(field.key);
    const sig = `${state.status}|${state.options.length}|${value}|${this.canvas.bot()?.id ?? ''}`;
    const hit = this.refOptionCache.get(field.key);
    if (hit && hit.sig === sig) return hit.opts;
    // A bot can't chain into itself.
    const own = source === 'chatbot' ? this.canvas.bot()?.id : undefined;
    const loaded = state.options.filter((o) => o.value !== own);
    const opts: MobileSelectOption[] = [
      { value: '', label: field.emptyLabel ?? '— None —' },
      ...loaded,
    ];
    if (value && state.status === 'ready' && !loaded.some((o) => o.value === value)) {
      opts.push({ value, label: `Unavailable (${value.slice(0, 8)}…)` });
    }
    this.refOptionCache.set(field.key, { sig, opts });
    return opts;
  }

  refStatus(field: FieldSchema): 'idle' | 'loading' | 'ready' | 'error' {
    return field.ref ? this.refOptionsService.state(field.ref)().status : 'ready';
  }

  refError(field: FieldSchema): string | null {
    return field.ref ? this.refOptionsService.state(field.ref)().error : null;
  }

  retryRef(field: FieldSchema): void {
    if (field.ref) this.refOptionsService.ensure(field.ref);
  }

  /** Empty choice is stored as `null` — what every node treats as unset
   *  (`create_lead` would reject an empty-string stage key). Picking a
   *  different template also clears the old template's variables. */
  onRefChange(field: FieldSchema, value: string): void {
    if (field.ref === 'template' && this.schema.some((f) => f.type === 'template_vars')) {
      this.setValues({ [field.key]: value || null, variables: {} });
      return;
    }
    this.setValue(field.key, value || null);
  }

  /** Read a possibly-nested value at `dot.path` from the config. */
  getValue(key: string): unknown {
    const parts = key.split('.');
    let cur: unknown = this.config;
    for (const p of parts) {
      if (cur === null || cur === undefined || typeof cur !== 'object') return undefined;
      cur = (cur as Record<string, unknown>)[p];
    }
    return cur;
  }

  /** Coerce for template `[value]` bindings so undefined doesn't
   *  leak into inputs as the literal string "undefined". */
  getText(key: string): string {
    const v = this.getValue(key);
    return v === null || v === undefined ? '' : String(v);
  }

  getNumber(key: string): number | null {
    const v = this.getValue(key);
    if (v === null || v === undefined || v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  getBool(key: string): boolean {
    return !!this.getValue(key);
  }

  getStringList(key: string): string[] {
    const v = this.getValue(key);
    return Array.isArray(v) ? v.map((x) => String(x)) : [];
  }

  getButtonList(key: string): ButtonRow[] {
    const v = this.getValue(key);
    if (!Array.isArray(v)) return [];
    return v.map((row, i) => {
      const r = (row ?? {}) as Record<string, unknown>;
      return {
        id: typeof r['id'] === 'string' ? (r['id'] as string) : `btn_${i + 1}`,
        title: typeof r['title'] === 'string' ? (r['title'] as string) : '',
      };
    });
  }

  /** Rebuild the config with `key` (dot path) replaced by `value` and
   *  emit the whole thing as a patch. Emitting the top-level slice
   *  keeps the merge in `canvas.updateNodeConfig` a plain object
   *  replace — no need to teach the store about deep merge. */
  setValue(key: string, value: unknown): void {
    this.setValues({ [key]: value });
  }

  /** Several `dot.path` → value writes emitted as ONE patch. */
  setValues(values: Record<string, unknown>): void {
    const next: Record<string, unknown> = this.deepClone(this.config);
    for (const [key, value] of Object.entries(values)) {
      const parts = key.split('.');
      let cur: Record<string, unknown> = next;
      for (let i = 0; i < parts.length - 1; i++) {
        const p = parts[i];
        const existing = cur[p];
        const nested =
          existing && typeof existing === 'object' && !Array.isArray(existing)
            ? (existing as Record<string, unknown>)
            : {};
        cur[p] = nested;
        cur = nested;
      }
      cur[parts[parts.length - 1]] = value;
    }
    this.patch.emit(next);
  }

  onText(key: string, value: string): void {
    this.setValue(key, value);
  }

  /** Insert a `{{path}}` token into a textarea at the caret position
   *  (or at the end if the textarea isn't focused). Preserves any
   *  selected text by replacing it with the token — same behaviour as
   *  HubSpot / Mailchimp merge-tag pickers.
   *
   *  Smart de-dupe: if the operator typed `{{` right before opening the
   *  picker (a natural "I want to insert a variable here" gesture), we
   *  swallow those two chars so the final text is a clean single-token
   *  `{{contact.first_name}}` instead of a broken `{{{{contact.first_name}}`.
   *
   *  Re-focuses the textarea + repositions the caret after the inserted
   *  token so the operator can keep typing without a click. */
  insertToken(
    textarea: HTMLTextAreaElement | HTMLInputElement,
    fieldKey: string,
    token: string,
  ): void {
    const value = textarea.value ?? '';
    let start = textarea.selectionStart ?? value.length;
    const end = textarea.selectionEnd ?? value.length;
    // If the two chars immediately before the caret are `{{`, back up
    // and drop them — the token already carries its own leading `{{`.
    if (start === end && start >= 2 && value.slice(start - 2, start) === '{{') {
      start -= 2;
    }
    const nextValue = value.slice(0, start) + token + value.slice(end);
    this.setValue(fieldKey, nextValue);
    // Wait for Angular to flush the value update, then place the caret
    // right after the inserted token so the next keystroke lands there.
    setTimeout(() => {
      textarea.focus();
      const caret = start + token.length;
      textarea.setSelectionRange(caret, caret);
    }, 0);
  }

  onNumber(key: string, raw: string): void {
    if (raw === '' || raw === null || raw === undefined) {
      this.setValue(key, null);
      return;
    }
    const n = Number(raw);
    if (Number.isFinite(n)) this.setValue(key, n);
  }

  onBool(key: string, checked: boolean): void {
    this.setValue(key, checked);
  }

  isChecked(key: string, value: string): boolean {
    return this.getStringList(key).includes(value);
  }

  /** Toggle one checkbox of a `multi_check` field, keeping the stored
   *  list in the field's option order. */
  toggleCheck(field: FieldSchema, value: string, checked: boolean): void {
    const current = new Set(this.getStringList(field.key));
    if (checked) current.add(value);
    else current.delete(value);
    this.setValue(
      field.key,
      (field.options ?? []).map((o) => o.value).filter((v) => current.has(v)),
    );
  }

  // --- duration (stored seconds, shown in minutes / hours / days) ---------

  /** Unit the operator picked per field — kept so typing "24" hours
   *  doesn't flip the display to "1" day mid-edit. */
  private readonly unitDrafts = signal<Record<string, DurationUnit>>({});

  durationUnit(key: string): DurationUnit {
    const picked = this.unitDrafts()[key];
    if (picked) return picked;
    const secs = this.getNumber(key) ?? 0;
    if (secs > 0 && secs % UNIT_SECONDS.days === 0) return 'days';
    if (secs > 0 && secs % UNIT_SECONDS.hours === 0) return 'hours';
    return 'minutes';
  }

  durationAmount(key: string): number | null {
    const secs = this.getNumber(key);
    if (secs === null) return null;
    return Math.round((secs / UNIT_SECONDS[this.durationUnit(key)]) * 100) / 100;
  }

  onDurationAmount(key: string, raw: string): void {
    const n = Number(raw);
    if (raw === '' || !Number.isFinite(n)) return;
    this.setValue(key, Math.round(n * UNIT_SECONDS[this.durationUnit(key)]));
  }

  onDurationUnit(key: string, unit: string): void {
    const amount = this.durationAmount(key);
    const next = unit as DurationUnit;
    this.unitDrafts.update((d) => ({ ...d, [key]: next }));
    if (amount !== null) this.setValue(key, Math.round(amount * UNIT_SECONDS[next]));
  }

  // --- megabytes (stored bytes, shown in MB) -------------------------------

  getMegabytes(key: string): number | null {
    const bytes = this.getNumber(key);
    return bytes === null ? null : Math.round((bytes / BYTES_PER_MB) * 10) / 10;
  }

  onMegabytes(key: string, raw: string): void {
    const n = Number(raw);
    if (raw === '' || !Number.isFinite(n) || n <= 0) return;
    this.setValue(key, Math.round(n * BYTES_PER_MB));
  }

  // --- key / value rows (stored as a flat object) --------------------------

  /** Rows being edited per field. A draft keeps a half-typed row (empty
   *  name) on screen; only rows with a name reach the stored object. */
  private readonly kvDrafts = signal<Record<string, KeyValueRow[]>>({});

  kvRows(key: string): KeyValueRow[] {
    const draft = this.kvDrafts()[key];
    if (draft) return draft;
    const v = this.getValue(key);
    if (!v || typeof v !== 'object' || Array.isArray(v)) return [];
    return Object.entries(v as Record<string, unknown>).map(([k, val]) => ({
      k,
      v: val === null || val === undefined ? '' : String(val),
    }));
  }

  setKvRow(key: string, idx: number, part: 'k' | 'v', value: string): void {
    this.commitKv(
      key,
      this.kvRows(key).map((row, i) => (i === idx ? { ...row, [part]: value } : row)),
    );
  }

  addKvRow(key: string): void {
    this.commitKv(key, [...this.kvRows(key), { k: '', v: '' }]);
  }

  removeKvRow(key: string, idx: number): void {
    this.commitKv(
      key,
      this.kvRows(key).filter((_, i) => i !== idx),
    );
  }

  private commitKv(key: string, rows: KeyValueRow[]): void {
    this.kvDrafts.update((d) => ({ ...d, [key]: rows }));
    this.setValue(key, this.kvObject(rows));
  }

  private kvObject(rows: KeyValueRow[]): Record<string, string> {
    const out: Record<string, string> = {};
    for (const row of rows) {
      const name = row.k.trim();
      if (name) out[name] = row.v;
    }
    return out;
  }

  // --- template variables (one input per `{{n}}` slot) ---------------------

  /** The picked template's positional slots (`['1', '2']`), and whether
   *  it uses named CRM variables that fill themselves on send.
   *  `unavailable` = the saved template isn't an approved WhatsApp one
   *  any more (or never was), so it isn't in the picker's list. */
  templateSlots(): {
    state: 'none' | 'loading' | 'unavailable' | 'ready';
    slots: string[];
    named: boolean;
  } {
    const id = this.getText('template_id');
    if (!id) return { state: 'none', slots: [], named: false };
    const body = this.refOptionsService.templateBody(id);
    if (body === null) {
      const status = this.refOptionsService.state('template')().status;
      const state = status === 'ready' ? 'unavailable' : 'loading';
      return { state, slots: [], named: false };
    }
    const slots = [...new Set([...body.matchAll(POSITIONAL_SLOT_RE)].map((m) => m[1]))].sort(
      (a, b) => Number(a) - Number(b),
    );
    return { state: 'ready', slots, named: NAMED_VAR_RE.test(body) };
  }

  /** Kept out of the template — `{{` there would be read as interpolation. */
  readonly templateVarPlaceholder = 'Text or {{contact.first_name}}';

  slotLabel(slot: string): string {
    return `{{${slot}}}`;
  }

  templateVar(key: string, slot: string): string {
    const v = this.getValue(key);
    if (!v || typeof v !== 'object') return '';
    const val = (v as Record<string, unknown>)[slot];
    return val === null || val === undefined ? '' : String(val);
  }

  setTemplateVar(key: string, slot: string, value: string): void {
    const v = this.getValue(key);
    const current = v && typeof v === 'object' && !Array.isArray(v) ? v : {};
    this.setValue(key, { ...(current as Record<string, unknown>), [slot]: value });
  }

  /** Insert a `{{path}}` token into a template-variable input. */
  insertTemplateVarToken(input: HTMLInputElement, key: string, slot: string, token: string): void {
    const value = input.value ?? '';
    const start = input.selectionStart ?? value.length;
    const end = input.selectionEnd ?? value.length;
    const next = value.slice(0, start) + token + value.slice(end);
    this.setTemplateVar(key, slot, next);
    setTimeout(() => {
      input.focus();
      const caret = start + token.length;
      input.setSelectionRange(caret, caret);
    }, 0);
  }

  addStringItem(key: string, raw: string): void {
    const trimmed = (raw ?? '').trim();
    if (!trimmed) return;
    const list = this.getStringList(key);
    if (list.includes(trimmed)) return;
    this.setValue(key, [...list, trimmed]);
  }

  removeStringItem(key: string, idx: number): void {
    const list = this.getStringList(key);
    this.setValue(
      key,
      list.filter((_, i) => i !== idx),
    );
  }

  addButtonItem(key: string, maxItems?: number): void {
    const list = this.getButtonList(key);
    if (maxItems !== undefined && list.length >= maxItems) return;
    const nextId = this.nextButtonId(list);
    this.setValue(key, [...list, { id: nextId, title: `Button ${list.length + 1}` }]);
  }

  removeButtonItem(key: string, idx: number): void {
    const list = this.getButtonList(key);
    const removed = list[idx];
    this.setValue(
      key,
      list.filter((_, i) => i !== idx),
    );
    if (removed?.id) this.portRemoved.emit(removed.id);
  }

  /** Edit a button's label. The id (= its port label) is generated once
   *  when the button is added and never changes, so the connection
   *  survives any relabelling. */
  updateButtonTitle(key: string, idx: number, title: string): void {
    const list = this.getButtonList(key).map((row, i) => (i === idx ? { ...row, title } : row));
    this.setValue(key, list);
  }

  /** What the operator is typing into each JSON field. The textarea
   *  shows this (not the re-formatted stored value) so the cursor never
   *  jumps; an invalid draft keeps the last good value stored and shows
   *  its parse error. Cleared on blur once valid. */
  protected readonly jsonDrafts = signal<Record<string, string>>({});

  jsonText(key: string): string {
    return this.jsonDrafts()[key] ?? this.getRawJson(key) ?? '';
  }

  jsonError(key: string): string | null {
    const raw = this.jsonDrafts()[key];
    if (raw === undefined || raw.trim() === '') return null;
    try {
      JSON.parse(raw);
      return null;
    } catch (e) {
      return e instanceof Error ? e.message : 'Invalid JSON';
    }
  }

  onJsonBlur(key: string): void {
    if (this.jsonError(key)) return;
    this.jsonDrafts.update((d) => {
      const next = { ...d };
      delete next[key];
      return next;
    });
  }

  getRawJson(key: string): string | null {
    const v = this.getValue(key);
    if (v === undefined) return '';
    try {
      return JSON.stringify(v, null, 2);
    } catch {
      return '';
    }
  }

  onJson(key: string, raw: string): void {
    this.jsonDrafts.update((d) => ({ ...d, [key]: raw }));
    try {
      const parsed = raw.trim() === '' ? null : JSON.parse(raw);
      this.setValue(key, parsed);
    } catch {
      // Keep the last-good value; template shows the parse error.
    }
  }

  /** Bubble a button-row port click up to the builder page which
   *  owns the connect state machine. */
  onPortClick(label: string, evt: Event): void {
    evt.stopPropagation();
    this.portClick.emit({ label, event: evt });
  }

  private nextButtonId(list: ButtonRow[]): string {
    const used = new Set(list.map((b) => b.id));
    for (let i = 1; i < 100; i++) {
      const cand = `btn_${i}`;
      if (!used.has(cand)) return cand;
    }
    return `btn_${Math.random().toString(36).slice(2, 8)}`;
  }

  private deepClone<T>(v: T): T {
    return JSON.parse(JSON.stringify(v)) as T;
  }
}
