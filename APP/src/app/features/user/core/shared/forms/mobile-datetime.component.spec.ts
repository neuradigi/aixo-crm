import { ComponentFixture, TestBed } from '@angular/core/testing';

import { DateTimePreset, MobileDateTimeComponent } from './mobile-datetime.component';

/**
 * update-status-refresh Step 5 — optional quick-pick chips under the
 * field: a pick emits its moment (local `YYYY-MM-DDTHH:mm`), never below
 * `min`, and callers that pass no presets render none.
 */
describe('MobileDateTimeComponent presets', () => {
  let fixture: ComponentFixture<MobileDateTimeComponent>;
  let emitted: string[];

  const tomorrowTen: DateTimePreset = {
    label: 'Tomorrow 10:00',
    at: (now) => new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 10, 0),
  };
  const yesterday: DateTimePreset = {
    label: 'Yesterday',
    at: (now) => new Date(now.getTime() - 86_400_000),
  };

  function setup(presets: DateTimePreset[], min = ''): void {
    emitted = [];
    TestBed.configureTestingModule({ imports: [MobileDateTimeComponent] });
    fixture = TestBed.createComponent(MobileDateTimeComponent);
    fixture.componentRef.setInput('presets', presets);
    fixture.componentRef.setInput('min', min);
    fixture.componentInstance.valueChange.subscribe((v) => emitted.push(v));
    fixture.detectChanges();
  }

  function chips(): HTMLButtonElement[] {
    return Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('button.chip'));
  }

  function local(d: Date): string {
    const p = (n: number): string => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(
      d.getMinutes(),
    )}`;
  }

  it('renders no chips when no presets are passed', () => {
    setup([]);
    expect(chips()).toEqual([]);
  });

  it('emits the preset moment as a local date-time', () => {
    setup([tomorrowTen]);
    chips()[0].click();
    const now = new Date();
    const expected = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 10, 0);
    expect(emitted).toEqual([local(expected)]);
  });

  it('never goes below min', () => {
    const min = local(new Date());
    setup([yesterday], min);
    chips()[0].click();
    expect(emitted).toEqual([min]);
  });
});

/**
 * Time-only mode (workflow Wait "Days later, at a set time"): `HH:mm`
 * in and out, hour + minute columns instead of a calendar.
 */
describe('MobileDateTimeComponent time mode', () => {
  let fixture: ComponentFixture<MobileDateTimeComponent>;
  let emitted: string[];

  function setup(value: string): void {
    emitted = [];
    TestBed.configureTestingModule({ imports: [MobileDateTimeComponent] });
    fixture = TestBed.createComponent(MobileDateTimeComponent);
    fixture.componentRef.setInput('mode', 'time');
    fixture.componentRef.setInput('value', value);
    fixture.componentInstance.valueChange.subscribe((v) => emitted.push(v));
    fixture.detectChanges();
  }

  function open(): void {
    (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('button')!.click();
    fixture.detectChanges();
  }

  function option(column: 'Hour' | 'Minute', label: string): HTMLButtonElement {
    const options = document.querySelectorAll<HTMLButtonElement>(
      `[aria-label="${column}"] [role="option"]`,
    );
    return Array.from(options).find((o) => o.textContent?.trim() === label)!;
  }

  it('shows the time on the trigger', () => {
    setup('10:00');
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('10:00');
  });

  it('marks the saved hour and minute as selected, with no calendar', () => {
    setup('10:00');
    open();
    expect(option('Hour', '10').getAttribute('aria-selected')).toBe('true');
    expect(option('Minute', '00').getAttribute('aria-selected')).toBe('true');
    expect(document.querySelector('[aria-label="Next month"]')).toBeNull();
  });

  it('picking an hour keeps the minutes and emits HH:mm', () => {
    setup('10:30');
    open();
    option('Hour', '14').click();
    expect(emitted).toEqual(['14:30']);
  });

  it('picking a minute keeps the hour', () => {
    setup('09:00');
    open();
    option('Minute', '45').click();
    expect(emitted).toEqual(['09:45']);
  });
});
