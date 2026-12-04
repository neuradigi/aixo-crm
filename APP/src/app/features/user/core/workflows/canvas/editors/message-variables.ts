/**
 * What a WhatsApp send step can put in a template's `{{n}}` slot — each
 * one a value the engine fills (`actions/send.py` `_message_scope`),
 * offered only for the triggers that carry it. Custom fields come from
 * the org's contact / lead definitions.
 */

import { CustomField } from '../../../custom-fields/custom-fields-api.service';

export interface MessageVariable {
  readonly path: string;
  readonly label: string;
  readonly group: string;
  /** What the preview shows in its place. */
  readonly sample: string;
}

const CONTACT: readonly MessageVariable[] = [
  { path: 'contact.first_name', label: 'First name', group: 'Contact', sample: 'Ravi' },
  { path: 'contact.last_name', label: 'Last name', group: 'Contact', sample: 'Kumar' },
  { path: 'contact.full_name', label: 'Full name', group: 'Contact', sample: 'Ravi Kumar' },
  { path: 'contact.phone', label: 'Phone', group: 'Contact', sample: '+91 98765 43210' },
  { path: 'contact.email', label: 'Email', group: 'Contact', sample: 'ravi@example.com' },
];

const COMPANY: readonly MessageVariable[] = [
  { path: 'org.name', label: 'Company name', group: 'Company', sample: 'Your company' },
];

const LEAD_OWNER: readonly MessageVariable[] = [
  { path: 'lead.owner_name', label: 'Lead owner name', group: 'Lead', sample: 'Priya Sharma' },
  {
    path: 'lead.owner_phone',
    label: 'Lead owner phone',
    group: 'Lead',
    sample: '+91 90000 00001',
  },
];

const APPOINTMENT: readonly MessageVariable[] = [
  { path: 'appointment.date', label: 'Date', group: 'Appointment', sample: 'Fri, 5 Dec 2026' },
  { path: 'appointment.time', label: 'Time', group: 'Appointment', sample: '10:30 AM' },
  { path: 'appointment.title', label: 'Title', group: 'Appointment', sample: 'Site visit' },
  { path: 'appointment.location', label: 'Location', group: 'Appointment', sample: 'Showroom' },
];

function customFieldVariables(
  entity: 'contact' | 'lead',
  group: string,
  fields: readonly CustomField[],
): MessageVariable[] {
  return fields.map((f) => ({
    path: `${entity}.custom_data.${f.field_key}`,
    label: f.field_label,
    group,
    sample: `[${f.field_label}]`,
  }));
}

/** The variables a step under a `eventType` trigger can fill. */
export function messageVariables(
  eventType: string,
  contactFields: readonly CustomField[],
  leadFields: readonly CustomField[],
): MessageVariable[] {
  const out = [...CONTACT, ...customFieldVariables('contact', 'Contact', contactFields)];
  out.push(...COMPANY);
  if (eventType.startsWith('lead.')) {
    out.push(...LEAD_OWNER, ...customFieldVariables('lead', 'Lead', leadFields));
  }
  if (eventType.startsWith('appointment.')) out.push(...APPOINTMENT);
  return out;
}

const VARIABLE_RE = /\{\{\s*([a-z_][a-z0-9_.]*)\s*\}\}/gi;

/** `text` with each `{{path}}` swapped for its sample value. */
export function previewText(text: string, variables: readonly MessageVariable[]): string {
  const samples = new Map(variables.map((v) => [v.path, v.sample]));
  return text.replace(VARIABLE_RE, (_match, path: string) => samples.get(path) ?? `[${path}]`);
}
