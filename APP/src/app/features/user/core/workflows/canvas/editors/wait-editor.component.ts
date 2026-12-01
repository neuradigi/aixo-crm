import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { MobileDateTimeComponent } from '../../../shared/forms/mobile-datetime.component';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { CanvasNode } from '../canvas-state.service';

type Mode = 'duration' | 'days_at_time' | 'until';

const MODE_OPTIONS: MobileSelectOption[] = [
  { value: 'duration', label: 'For a set time' },
  { value: 'days_at_time', label: 'Days later, at a set time' },
  { value: 'until', label: 'Until a date and time' },
];

const UNITS = [
  { value: 'minutes', label: 'minute(s)', singular: 'minute', multiplier: 60 },
  { value: 'hours', label: 'hour(s)', singular: 'hour', multiplier: 3600 },
  { value: 'days', label: 'day(s)', singular: 'day', multiplier: 86400 },
] as const;

type Unit = (typeof UNITS)[number];

/** ISO weekday numbers, as the engine stores them (1 = Mon … 7 = Sun). */
const WEEKDAYS = [
  { iso: 1, label: 'Mon' },
  { iso: 2, label: 'Tue' },
  { iso: 3, label: 'Wed' },
  { iso: 4, label: 'Thu' },
  { iso: 5, label: 'Fri' },
  { iso: 6, label: 'Sat' },
  { iso: 7, label: 'Sun' },
] as const;

/** Bounds the engine enforces (`tasks/workflow-builder-contract` D16, sequences Step 5). */
const MIN_SECONDS = 60;
const MAX_SECONDS = 30 * 86400;
const MAX_DAYS = 30;
const MAX_UNTIL_DAYS_AHEAD = 365;
const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;

/** Keys owned by each mode — switching mode clears the others. */
const CLEARED: Record<string, undefined> = {
  amount: undefined,
  unit: undefined,
  delay_seconds: undefined,
  days: undefined,
  at_time: undefined,
  weekdays: undefined,
  until_local: undefined,
};

function unitOf(value: unknown): Unit | undefined {
  return UNITS.find((u) => u.value === value);
}

/** Largest unit that divides a saved duration evenly. */
function unitFor(seconds: number): Unit {
  return [...UNITS].reverse().find((u) => seconds % u.multiplier === 0) ?? UNITS[0];
}

/** `YYYY-MM-DDTHH:mm` for tomorrow 10:00, browser-local. */
function tomorrowAtTen(): string {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T10:00`;
}

/**
 * Wait (delay), three modes:
 *  - **For a set time** — `amount` + `unit` → `delay_seconds` (1 minute – 30 days).
 *    A Wait saved before the duration was always written has no
 *    `delay_seconds`; the engine runs it as 1 minute, so that is what it
 *    shows until someone picks one.
 *  - **Days later, at a set time** — `days` (0-30) calendar days later at
 *    `at_time`, optionally only on some `weekdays`, in the org's timezone.
 *  - **Until a date and time** — `until_local`, in the org's timezone.
 */
@Component({
  selector: 'app-wait-editor',
  standalone: true,
  imports: [CommonModule, FormsModule, MobileSelectComponent, MobileDateTimeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './wait-editor.component.html',
})
export class WaitEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly modeOptions = MODE_OPTIONS;
  readonly unitOptions: MobileSelectOption[] = UNITS.map((u) => ({
    value: u.value,
    label: u.label,
  }));
  readonly weekdayOptions = WEEKDAYS;
  readonly maxDays = MAX_DAYS;

  private readonly config = computed(() => this.node().config ?? {});

  readonly mode = computed<Mode>(() => {
    const mode = this.config()['mode'];
    return mode === 'days_at_time' || mode === 'until' ? mode : 'duration';
  });

  // --- For a set time --------------------------------------------------

  private readonly savedSeconds = computed<number | null>(() => {
    const value = this.config()['delay_seconds'];
    return typeof value === 'number' ? value : null;
  });

  /** No duration saved yet — the engine waits 1 minute. */
  readonly notSet = computed(() => this.savedSeconds() === null);

  readonly unit = computed<Unit>(() => {
    const saved = this.savedSeconds();
    return unitOf(this.config()['unit']) ?? (saved === null ? UNITS[0] : unitFor(saved));
  });

  readonly amount = computed<number>(() => {
    const amount = this.config()['amount'];
    if (typeof amount === 'number') return amount;
    const saved = this.savedSeconds();
    return saved === null ? 1 : saved / this.unit().multiplier;
  });

  readonly maxAmount = computed(() => Math.floor(MAX_SECONDS / this.unit().multiplier));

  private readonly seconds = computed(() => this.amount() * this.unit().multiplier);

  readonly durationInRange = computed(
    () =>
      Number.isInteger(this.amount()) &&
      this.seconds() >= MIN_SECONDS &&
      this.seconds() <= MAX_SECONDS,
  );

  readonly durationSummary = computed(() => {
    const amount = this.amount();
    const unit = this.unit();
    return `${amount} ${amount === 1 ? unit.singular : `${unit.singular}s`}`;
  });

  // --- Days later, at a set time ---------------------------------------

  readonly days = computed<number>(() => {
    const days = this.config()['days'];
    return typeof days === 'number' ? days : 1;
  });

  readonly atTime = computed<string>(() => {
    const at = this.config()['at_time'];
    return typeof at === 'string' ? at : '';
  });

  readonly weekdays = computed<number[]>(() => {
    const days = this.config()['weekdays'];
    return Array.isArray(days) ? days.filter((d): d is number => typeof d === 'number') : [];
  });

  readonly daysValid = computed(
    () => Number.isInteger(this.days()) && this.days() >= 0 && this.days() <= MAX_DAYS,
  );
  readonly atTimeValid = computed(() => HHMM.test(this.atTime()));

  readonly daysSummary = computed(() => {
    const days = this.days();
    const when =
      days === 0
        ? `the next ${this.atTime()}`
        : days === 1
          ? `the next day at ${this.atTime()}`
          : `${days} days later at ${this.atTime()}`;
    const picked = this.weekdays();
    const only = picked.length
      ? `, on ${WEEKDAYS.filter((d) => picked.includes(d.iso))
          .map((d) => d.label)
          .join(', ')} only`
      : '';
    return `Continues ${when}${only}.`;
  });

  // --- Until a date and time -------------------------------------------

  readonly untilLocal = computed<string>(() => {
    const until = this.config()['until_local'];
    return typeof until === 'string' ? until : '';
  });

  private readonly untilDate = computed<Date | null>(() => {
    const value = this.untilLocal();
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date : null;
  });

  readonly untilPast = computed(() => {
    const date = this.untilDate();
    return date !== null && date.getTime() < Date.now();
  });

  readonly untilTooFar = computed(() => {
    const date = this.untilDate();
    return date !== null && date.getTime() > Date.now() + MAX_UNTIL_DAYS_AHEAD * 86400_000;
  });

  readonly untilValue = computed(() => this.untilDate());

  // --- validity --------------------------------------------------------

  private readonly valid = computed(() => {
    switch (this.mode()) {
      case 'days_at_time':
        return this.daysValid() && this.atTimeValid();
      case 'until':
        return this.untilDate() !== null && !this.untilTooFar();
      default:
        return !this.notSet() && this.durationInRange();
    }
  });

  constructor() {
    effect(() => this.validityChange.emit(this.valid()));
  }

  onModeChange(value: string): void {
    if (value === this.mode()) return;
    if (value === 'days_at_time') {
      this.configChange.emit({ ...CLEARED, mode: value, days: 1, at_time: '10:00' });
    } else if (value === 'until') {
      this.configChange.emit({ ...CLEARED, mode: value, until_local: tomorrowAtTen() });
    } else {
      this.configChange.emit({
        ...CLEARED,
        mode: 'duration',
        amount: 1,
        unit: 'hours',
        delay_seconds: 3600,
      });
    }
  }

  onAmountChange(value: number): void {
    this.emitDuration(Number.isFinite(value) ? Math.trunc(value) : 0, this.unit());
  }

  onUnitChange(value: string): void {
    const unit = unitOf(value);
    if (unit) this.emitDuration(this.amount(), unit);
  }

  onDaysChange(value: number): void {
    this.configChange.emit({ days: Number.isFinite(value) ? Math.trunc(value) : 0 });
  }

  onAtTimeChange(value: string): void {
    this.configChange.emit({ at_time: value });
  }

  isWeekdaySelected(iso: number): boolean {
    return this.weekdays().includes(iso);
  }

  toggleWeekday(iso: number): void {
    const current = this.weekdays();
    const next = current.includes(iso)
      ? current.filter((d) => d !== iso)
      : [...current, iso].sort((a, b) => a - b);
    // No days picked = any day.
    this.configChange.emit({ weekdays: next.length ? next : undefined });
  }

  onUntilChange(value: string): void {
    this.configChange.emit({ until_local: value });
  }

  private emitDuration(amount: number, unit: Unit): void {
    this.configChange.emit({
      amount,
      unit: unit.value,
      delay_seconds: amount * unit.multiplier,
    });
  }
}
