/** ISO weekday numbers, as the engine stores them (1 = Mon … 7 = Sun). */
export const WEEKDAYS = [
  { iso: 1, label: 'Mon' },
  { iso: 2, label: 'Tue' },
  { iso: 3, label: 'Wed' },
  { iso: 4, label: 'Thu' },
  { iso: 5, label: 'Fri' },
  { iso: 6, label: 'Sat' },
  { iso: 7, label: 'Sun' },
] as const;

/** When a "Days later, at a set time" wait continues — "the next 16:02",
 *  "2 days later at 10:00, on Mon, Tue only". */
export function daysAtTimeWhen(days: number, atTime: string, weekdays: number[]): string {
  const when =
    days === 0
      ? `the next ${atTime}`
      : days === 1
        ? `the next day at ${atTime}`
        : `${days} days later at ${atTime}`;
  const only = weekdays.length
    ? `, on ${WEEKDAYS.filter((d) => weekdays.includes(d.iso))
        .map((d) => d.label)
        .join(', ')} only`
    : '';
  return `${when}${only}`;
}

const SECONDS_PER = [
  { seconds: 86400, singular: 'day' },
  { seconds: 3600, singular: 'hour' },
  { seconds: 60, singular: 'minute' },
] as const;

/** "2 hours" — the largest unit that divides `seconds` evenly. */
function durationText(seconds: number): string {
  const unit = SECONDS_PER.find((u) => seconds % u.seconds === 0) ?? SECONDS_PER[2];
  const amount = Math.max(1, Math.round(seconds / unit.seconds));
  return `${amount} ${unit.singular}${amount === 1 ? '' : 's'}`;
}

/** One line for a Wait node's canvas card, from its saved config. */
export function waitCardSummary(config: Record<string, unknown>): string {
  const mode = config['mode'];
  if (mode === 'days_at_time') {
    const days = typeof config['days'] === 'number' ? config['days'] : 1;
    const at = config['at_time'];
    if (typeof at !== 'string' || at === '') return 'Pick a time';
    const weekdays = Array.isArray(config['weekdays'])
      ? config['weekdays'].filter((d): d is number => typeof d === 'number')
      : [];
    return `Continues ${daysAtTimeWhen(days, at, weekdays)}`;
  }
  if (mode === 'until') {
    const until = config['until_local'];
    return typeof until === 'string' && until !== ''
      ? `Continues on ${until.replace('T', ' at ')}`
      : 'Pick a date and time';
  }
  const seconds = config['delay_seconds'];
  return typeof seconds === 'number' ? `Waits ${durationText(seconds)}` : 'Waits 1 minute';
}
