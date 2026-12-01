import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';

const UNITS = [
  { value: 'minutes', label: 'minute(s)', singular: 'minute', multiplier: 60 },
  { value: 'hours', label: 'hour(s)', singular: 'hour', multiplier: 3600 },
  { value: 'days', label: 'day(s)', singular: 'day', multiplier: 86400 },
] as const;

type Unit = (typeof UNITS)[number];

/** Bounds the engine enforces on a Wait (`tasks/workflow-builder-contract` D16). */
const MIN_SECONDS = 60;
const MAX_SECONDS = 30 * 86400;

function unitOf(value: unknown): Unit | undefined {
  return UNITS.find((u) => u.value === value);
}

/** Largest unit that divides a saved duration evenly. */
function unitFor(seconds: number): Unit {
  return [...UNITS].reverse().find((u) => seconds % u.multiplier === 0) ?? UNITS[0];
}

/**
 * Wait (delay). Always saves `amount`, `unit` and `delay_seconds`
 * together, bounded 1 minute – 30 days. A Wait saved before the
 * duration was always written has no `delay_seconds`; the engine runs
 * it as 1 minute, so that is what it shows until someone picks one.
 */
@Component({
  selector: 'app-wait-editor',
  standalone: true,
  imports: [CommonModule, FormsModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './wait-editor.component.html',
})
export class WaitEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly unitOptions: MobileSelectOption[] = UNITS.map((u) => ({
    value: u.value,
    label: u.label,
  }));

  private readonly savedSeconds = computed<number | null>(() => {
    const value = this.node().config?.['delay_seconds'];
    return typeof value === 'number' ? value : null;
  });

  /** No duration saved yet — the engine waits 1 minute. */
  readonly notSet = computed(() => this.savedSeconds() === null);

  readonly unit = computed<Unit>(() => {
    const saved = this.savedSeconds();
    return unitOf(this.node().config?.['unit']) ?? (saved === null ? UNITS[0] : unitFor(saved));
  });

  readonly amount = computed<number>(() => {
    const amount = this.node().config?.['amount'];
    if (typeof amount === 'number') return amount;
    const saved = this.savedSeconds();
    return saved === null ? 1 : saved / this.unit().multiplier;
  });

  readonly maxAmount = computed(() => Math.floor(MAX_SECONDS / this.unit().multiplier));

  private readonly seconds = computed(() => this.amount() * this.unit().multiplier);

  readonly inRange = computed(
    () =>
      Number.isInteger(this.amount()) &&
      this.seconds() >= MIN_SECONDS &&
      this.seconds() <= MAX_SECONDS,
  );

  readonly summary = computed(() => {
    const amount = this.amount();
    const unit = this.unit();
    return `${amount} ${amount === 1 ? unit.singular : `${unit.singular}s`}`;
  });

  constructor() {
    effect(() => this.validityChange.emit(!this.notSet() && this.inRange()));
  }

  onAmountChange(value: number): void {
    this.emit(Number.isFinite(value) ? Math.trunc(value) : 0, this.unit());
  }

  onUnitChange(value: string): void {
    const unit = unitOf(value);
    if (unit) this.emit(this.amount(), unit);
  }

  private emit(amount: number, unit: Unit): void {
    this.configChange.emit({
      amount,
      unit: unit.value,
      delay_seconds: amount * unit.multiplier,
    });
  }
}
