/**
 * "Stop this sequence when…" options — mirrors `core/workflows/stop_rules.py`
 * (`tasks/workflow-sequences`). Lead / invoice options only fit workflows
 * whose trigger is a lead / invoice event; the rest fit any workflow. The
 * server re-checks every save.
 */
export interface StopRuleOption {
  key: string;
  label: string;
  hint: string;
  /** Record kind the trigger must be about, or `null` for any workflow. */
  entity: 'lead' | 'invoice' | null;
  /** Events that set it off (empty = checked from the record before each step). */
  events: readonly string[];
  /** Ending counts as the workflow's goal reached. */
  goal: boolean;
}

export const STOP_RULES: readonly StopRuleOption[] = [
  {
    key: 'lead_won',
    label: 'Lead won',
    hint: 'Counts as a success.',
    entity: 'lead',
    events: ['lead.converted'],
    goal: true,
  },
  {
    key: 'lead_lost',
    label: 'Lead lost',
    hint: '',
    entity: 'lead',
    events: ['lead.lost'],
    goal: false,
  },
  {
    key: 'lead_worked',
    label: 'Lead worked on',
    hint: 'A call, note or stage change on the lead after it entered.',
    entity: 'lead',
    events: [],
    goal: false,
  },
  {
    key: 'meeting_booked',
    label: 'Meeting booked',
    hint: 'Counts as a success.',
    entity: null,
    events: ['appointment.booked'],
    goal: true,
  },
  {
    key: 'invoice_paid',
    label: 'Invoice paid',
    hint: 'Counts as a success. A voided invoice stops it too.',
    entity: 'invoice',
    events: ['invoice.paid'],
    goal: true,
  },
  {
    key: 'replied',
    label: 'Replied',
    hint: 'WhatsApp message or email reply from the person.',
    entity: null,
    events: ['whatsapp.message_received', 'email.replied'],
    goal: false,
  },
  {
    key: 'email_bounced',
    label: 'Email bounced',
    hint: '',
    entity: null,
    events: ['email.bounced'],
    goal: false,
  },
];

function triggerEntity(eventType: string): 'lead' | 'invoice' | null {
  if (eventType.startsWith('lead.')) return 'lead';
  if (eventType.startsWith('invoice.')) return 'invoice';
  return null;
}

/** Options that fit a workflow starting from `eventType`. */
export function stopRulesFor(eventType: string): StopRuleOption[] {
  const entity = triggerEntity(eventType);
  return STOP_RULES.filter(
    (r) => (r.entity === null || r.entity === entity) && !r.events.includes(eventType),
  );
}

/** Ticked for a new lead-triggered workflow: nurtures stop once the lead
 *  is won or lost unless the user unticks them. */
export const DEFAULT_LEAD_STOP_RULES: readonly string[] = ['lead_won', 'lead_lost'];

/** `keys` without the ones that no longer fit the trigger (sent on save). */
export function allowedStopRules(keys: readonly string[], eventType: string): string[] {
  const allowed = new Set(stopRulesFor(eventType).map((r) => r.key));
  return keys.filter((k) => allowed.has(k));
}

const END_REASONS: Record<string, string> = {
  archived: 'Stopped: workflow archived',
  removed_by_workflow: 'Stopped: removed by another workflow',
  lead_missing: 'Stopped: the lead was deleted',
  invoice_missing: 'Stopped: the invoice was deleted',
  invoice_void: 'Stopped: the invoice was voided',
  tag_removed: 'Stopped: the tag was removed',
};

/** Run history text for a run's `end_reason`, or `null`. */
export function endReasonLabel(code: string | null | undefined): string | null {
  if (!code) return null;
  if (code.startsWith('stop:')) {
    const rule = STOP_RULES.find((r) => r.key === code.slice('stop:'.length));
    if (!rule) return 'Stopped by a stop rule';
    return `${rule.goal ? 'Goal' : 'Stopped'}: ${rule.label.toLowerCase()}`;
  }
  return END_REASONS[code] ?? `Stopped: ${code.replace(/_/g, ' ')}`;
}

const SKIP_REASONS: Record<string, string> = {
  deferred_quiet_hours: 'Held for quiet hours — sent when they end',
  defer_invalid: 'Skipped: quiet hours are set up so nothing can be sent',
  deferred_too_long: 'Skipped: held by quiet hours too many times',
  duplicate_today: 'Skipped: the same message already went to this person today',
  invalid_phone: 'Skipped: the phone number is not a valid WhatsApp number',
  blocked: 'Skipped: this number is on the WhatsApp block list',
};

const MESSAGE_STATUS_LABELS: Record<string, string> = {
  sent: 'Sent',
  delivered: 'Delivered',
  read: 'Read',
  failed: 'Failed',
};

/** Run history text for a sent message's delivery status. */
export function messageStatusLabel(status: string): string {
  return MESSAGE_STATUS_LABELS[status] ?? status;
}

/** Run history text for a step's `skip_reason`. */
export function skipReasonLabel(code: string): string {
  return SKIP_REASONS[code] ?? `Skipped: ${code.replace(/_/g, ' ')}`;
}
