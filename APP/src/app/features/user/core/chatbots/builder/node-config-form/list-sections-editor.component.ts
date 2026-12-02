import { ChangeDetectionStrategy, Component, EventEmitter, Input, Output } from '@angular/core';
import { LucideAngularModule } from 'lucide-angular';

interface ListRow {
  id: string;
  title: string;
  description?: string;
}

interface ListSection {
  title: string;
  rows: ListRow[];
}

/** WhatsApp list-message limits. */
const MAX_ROWS = 10;
const MAX_TITLE = 24;
const MAX_DESCRIPTION = 72;

/**
 * Visual editor for a List node's `sections` — replaces the raw JSON
 * textarea. Sections hold option rows (title + optional description);
 * every row owns an inline output port on the card's right edge, the
 * same pattern as the Text Button rows. Row ids are generated once and
 * never edited, so a row's connection survives any relabelling.
 */
@Component({
  selector: 'app-list-sections-editor',
  standalone: true,
  imports: [LucideAngularModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="space-y-3">
      @for (section of sections; track $index; let si = $index) {
        <div class="space-y-1.5">
          <div class="flex items-center gap-2">
            <input
              type="text"
              [value]="section.title"
              (input)="setSectionTitle(si, $any($event.target).value)"
              [attr.maxlength]="maxTitle"
              [placeholder]="sections.length > 1 ? 'Section title' : 'Section title (optional)'"
              [attr.aria-label]="'Section ' + (si + 1) + ' title'"
              class="flex-1 min-w-0 px-2 py-1 text-[11px] font-semibold bg-app text-default border border-subtle rounded-md focus:outline-none focus:border-accent"
            />
            @if (sections.length > 1) {
              <button
                type="button"
                (click)="removeSection(si)"
                class="p-1 rounded hover:bg-red-500/10 text-muted hover:text-red-500"
                aria-label="Remove section"
                title="Remove section"
              >
                <lucide-icon name="trash-2" size="12"></lucide-icon>
              </button>
            }
          </div>

          @for (row of section.rows; track $index; let ri = $index) {
            <div class="relative p-2 pr-4 border border-subtle bg-app rounded-md space-y-1">
              <div class="flex items-center gap-2">
                <span
                  class="w-1.5 h-1.5 rounded-full bg-accent flex-shrink-0"
                  aria-hidden="true"
                ></span>
                <input
                  type="text"
                  [value]="row.title"
                  (input)="setRow(si, ri, 'title', $any($event.target).value)"
                  [attr.maxlength]="maxTitle"
                  placeholder="Option title"
                  [attr.aria-label]="'Option ' + (ri + 1) + ' title'"
                  class="flex-1 min-w-0 px-1.5 py-1 text-xs bg-surface text-default border border-subtle rounded focus:outline-none focus:border-accent"
                />
                <span class="text-[10px] text-muted tabular-nums flex-shrink-0">
                  {{ row.title.length }}/{{ maxTitle }}
                </span>
                @if (totalRows > 1) {
                  <button
                    type="button"
                    (click)="removeRow(si, ri)"
                    class="p-1 rounded hover:bg-red-500/10 text-muted hover:text-red-500"
                    aria-label="Remove option"
                  >
                    <lucide-icon name="trash-2" size="12"></lucide-icon>
                  </button>
                }
              </div>
              <input
                type="text"
                [value]="row.description ?? ''"
                (input)="setRow(si, ri, 'description', $any($event.target).value)"
                [attr.maxlength]="maxDescription"
                placeholder="Description (optional)"
                [attr.aria-label]="'Option ' + (ri + 1) + ' description'"
                class="w-full px-1.5 py-1 text-[11px] bg-surface text-muted border border-subtle rounded focus:outline-none focus:border-accent"
              />
              @if (nodeId) {
                <span
                  [attr.data-port]="'out:' + nodeId + '::' + row.id"
                  (click)="onPortClick(row.id, $event)"
                  (keydown.enter)="onPortClick(row.id, $event); $event.preventDefault()"
                  (keydown.space)="onPortClick(row.id, $event); $event.preventDefault()"
                  (mousedown)="$event.stopPropagation()"
                  tabindex="0"
                  role="button"
                  [class]="
                    'absolute right-[-16px] top-1/2 -translate-y-1/2 w-4 h-4 rounded-full border-2 border-accent cursor-pointer transition-all shadow-sm ' +
                    (nodeIsPending && pendingPortLabel === row.id
                      ? 'bg-accent scale-110'
                      : 'bg-surface hover:bg-accent hover:scale-110')
                  "
                  title="Click to start a connection from this option"
                  [attr.aria-label]="'Connect from option “' + (row.title || 'untitled') + '”'"
                ></span>
              }
            </div>
          }

          @if (totalRows < maxRows) {
            <button
              type="button"
              (click)="addRow(si)"
              class="w-full flex items-center justify-center gap-1.5 px-2 py-1.5 text-xs font-medium bg-accent-soft text-accent hover:brightness-110 rounded-md border border-dashed border-accent/40"
            >
              <lucide-icon name="plus" size="12"></lucide-icon>
              Add option
            </button>
          }
        </div>
      }

      <div class="flex items-center justify-between gap-2">
        @if (totalRows < maxRows) {
          <button
            type="button"
            (click)="addSection()"
            class="inline-flex items-center gap-1 text-[11px] font-medium text-muted hover:text-default"
          >
            <lucide-icon name="plus" size="12"></lucide-icon>
            Add section
          </button>
        } @else {
          <span class="text-[10px] text-muted">WhatsApp allows {{ maxRows }} options.</span>
        }
        <span class="text-[10px] text-muted tabular-nums"
          >{{ totalRows }} / {{ maxRows }} options</span
        >
      </div>
    </div>
  `,
})
export class ListSectionsEditorComponent {
  readonly maxRows = MAX_ROWS;
  readonly maxTitle = MAX_TITLE;
  readonly maxDescription = MAX_DESCRIPTION;

  sections: ListSection[] = [];

  /** The node config's raw `sections` value — normalised on the way in. */
  @Input({ required: true }) set value(raw: unknown) {
    this.sections = normaliseSections(raw);
  }
  @Input() nodeId: string | null = null;
  @Input() pendingPortLabel: string | null = null;
  @Input() nodeIsPending = false;

  @Output() readonly valueChange = new EventEmitter<ListSection[]>();
  @Output() readonly portClick = new EventEmitter<{ label: string; event: Event }>();
  /** A row was removed — the canvas drops the edge hanging off it. */
  @Output() readonly portRemoved = new EventEmitter<string>();

  get totalRows(): number {
    return this.sections.reduce((n, s) => n + s.rows.length, 0);
  }

  setSectionTitle(si: number, title: string): void {
    this.emit(this.sections.map((s, i) => (i === si ? { ...s, title } : s)));
  }

  setRow(si: number, ri: number, field: 'title' | 'description', value: string): void {
    const patchRow = (r: ListRow): ListRow => {
      if (field === 'title') return { ...r, title: value };
      const { description: _dropped, ...rest } = r;
      return value ? { ...rest, description: value } : rest;
    };
    this.emit(
      this.sections.map((s, i) =>
        i === si ? { ...s, rows: s.rows.map((r, j) => (j === ri ? patchRow(r) : r)) } : s,
      ),
    );
  }

  addRow(si: number): void {
    if (this.totalRows >= MAX_ROWS) return;
    const row = { id: this.nextRowId(), title: `Option ${this.totalRows + 1}` };
    this.emit(this.sections.map((s, i) => (i === si ? { ...s, rows: [...s.rows, row] } : s)));
  }

  removeRow(si: number, ri: number): void {
    const removed = this.sections[si]?.rows[ri];
    if (!removed) return;
    const next = this.sections
      .map((s, i) => (i === si ? { ...s, rows: s.rows.filter((_, j) => j !== ri) } : s))
      .filter((s) => s.rows.length > 0);
    this.emit(next);
    this.portRemoved.emit(removed.id);
  }

  addSection(): void {
    if (this.totalRows >= MAX_ROWS) return;
    const row = { id: this.nextRowId(), title: `Option ${this.totalRows + 1}` };
    this.emit([...this.sections, { title: '', rows: [row] }]);
  }

  removeSection(si: number): void {
    const removed = this.sections[si];
    if (!removed) return;
    this.emit(this.sections.filter((_, i) => i !== si));
    for (const row of removed.rows) this.portRemoved.emit(row.id);
  }

  onPortClick(label: string, evt: Event): void {
    evt.stopPropagation();
    this.portClick.emit({ label, event: evt });
  }

  private emit(next: ListSection[]): void {
    this.sections = next;
    this.valueChange.emit(next);
  }

  private nextRowId(): string {
    const used = new Set(this.sections.flatMap((s) => s.rows.map((r) => r.id)));
    let n = 1;
    while (used.has(`row_${n}`)) n += 1;
    return `row_${n}`;
  }
}

/** Coerce whatever the config holds into sections with string fields
 *  and a unique id on every row (older bots may carry hand-written JSON). */
function normaliseSections(raw: unknown): ListSection[] {
  if (!Array.isArray(raw)) return [];
  const records = raw.map((s) => (s ?? {}) as Record<string, unknown>);
  const rowsOf = (section: Record<string, unknown>): Record<string, unknown>[] =>
    (Array.isArray(section['rows']) ? (section['rows'] as unknown[]) : []).map(
      (r) => (r ?? {}) as Record<string, unknown>,
    );
  const used = new Set(
    records.flatMap((s) => rowsOf(s).map((r) => r['id'])).filter((id) => typeof id === 'string'),
  );
  let n = 0;
  const freshId = (): string => {
    do n += 1;
    while (used.has(`row_${n}`));
    used.add(`row_${n}`);
    return `row_${n}`;
  };
  return records.map((section) => ({
    title: typeof section['title'] === 'string' ? section['title'] : '',
    rows: rowsOf(section).map((row) => {
      const description = typeof row['description'] === 'string' ? row['description'] : '';
      return {
        id: typeof row['id'] === 'string' && row['id'] ? row['id'] : freshId(),
        title: typeof row['title'] === 'string' ? row['title'] : '',
        ...(description ? { description } : {}),
      };
    }),
  }));
}
