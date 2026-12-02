import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';

import { CanvasNode } from '../canvas-state.service';

/** Engine bounds (`CreateInvoiceConfig` / `InvoiceLineConfig`). */
const MAX_LINES = 20;
const MAX_QTY = 1_000;
const MAX_UNIT_PRICE = 10_000_000;

/** One saved line; a key is left out while it's empty, so a half-built
 *  line still saves as a draft. */
interface InvoiceLine {
  description?: string;
  qty?: number;
  unit_price?: number;
  tax_pct?: number;
}

function roundCents(value: number): number {
  return Math.round(value * 100) / 100;
}

function withoutEmpty(line: Record<string, unknown>): InvoiceLine {
  return Object.fromEntries(
    Object.entries(line).filter(([, v]) => v !== undefined && v !== null && v !== ''),
  ) as InvoiceLine;
}

/**
 * `record.create_invoice` — the engine's `CreateInvoiceConfig`: a draft
 * invoice for the run's contact, in the company's currency, with up to 20
 * lines (description, quantity, unit price, tax % — blank takes the
 * company's rate) and optional notes. The invoice and its lines are saved
 * together or not at all.
 */
@Component({
  selector: 'app-create-invoice-editor',
  standalone: true,
  imports: [FormsModule, LucideAngularModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './create-invoice-editor.component.html',
})
export class CreateInvoiceEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly maxLines = MAX_LINES;
  readonly maxQty = MAX_QTY;
  readonly maxUnitPrice = MAX_UNIT_PRICE;

  readonly lines = computed<InvoiceLine[]>(() => {
    const raw = this.node().config?.['lines'];
    return Array.isArray(raw)
      ? raw.filter((row): row is InvoiceLine => typeof row === 'object' && row !== null)
      : [];
  });
  readonly notes = computed<string>(() => (this.node().config?.['notes'] as string) ?? '');

  readonly problem = computed<string | null>(() => {
    const lines = this.lines();
    if (lines.length === 0) return 'Add at least one line.';
    for (const [i, line] of lines.entries()) {
      if (!line.description?.trim()) return `Line ${i + 1}: say what it's for.`;
      if (typeof line.unit_price !== 'number') return `Line ${i + 1}: set the unit price.`;
    }
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  /** Quantity x unit price, before tax. */
  amount(line: InvoiceLine): string {
    return ((line.qty ?? 1) * (line.unit_price ?? 0)).toFixed(2);
  }

  addLine(): void {
    if (this.lines().length >= MAX_LINES) return;
    this.configChange.emit({ lines: [...this.lines(), { qty: 1 }] });
  }
  removeLine(index: number): void {
    const lines = this.lines().filter((_, i) => i !== index);
    this.configChange.emit({ lines: lines.length > 0 ? lines : undefined });
  }
  onDescriptionChange(index: number, value: string): void {
    this.patchLine(index, { description: value });
  }
  onQtyChange(index: number, value: number | null): void {
    const qty = typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : 1;
    this.patchLine(index, { qty: Math.min(MAX_QTY, Math.max(1, qty)) });
  }
  onUnitPriceChange(index: number, value: number | null): void {
    const price =
      typeof value === 'number' && Number.isFinite(value)
        ? Math.min(MAX_UNIT_PRICE, Math.max(0, roundCents(value)))
        : undefined;
    this.patchLine(index, { unit_price: price });
  }
  onTaxChange(index: number, value: number | null): void {
    const tax =
      typeof value === 'number' && Number.isFinite(value)
        ? Math.min(100, Math.max(0, roundCents(value)))
        : undefined;
    this.patchLine(index, { tax_pct: tax });
  }
  onNotesChange(value: string): void {
    this.configChange.emit({ notes: value || null });
  }

  private patchLine(index: number, change: Partial<InvoiceLine>): void {
    this.configChange.emit({
      lines: this.lines().map((line, i) =>
        i === index ? withoutEmpty({ ...line, ...change }) : line,
      ),
    });
  }
}
