import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import type {
  TemplateChannel,
  TemplateDisplayStatus,
  TemplateExternalStatus,
  TemplateInternalStatus,
} from './templates-api.service';

/**
 * Status badge, three mutually exclusive modes — callers pass one of:
 *
 * - `internal` — the review workflow status, as a pill (editor);
 * - `external` — the provider's status, as a pill; hidden when ``n_a``
 *   so non-WA / non-SMS-DLT rows don't carry visual noise (editor);
 * - `displayStatus` (+ `channel`) — the one merged status the library
 *   list shows, as coloured uppercase text (templates-page-refresh).
 *
 * A rejected badge (external or display) with a `rejectionReason` shows
 * Meta's reason on hover / focus. Tailwind-only.
 */
interface BadgeDescriptor {
  label: string;
  classes: string;
}

const PILL =
  'inline-flex max-w-full items-center rounded-md px-1 py-0.5 text-[11px] leading-tight font-medium whitespace-nowrap ring-1 ring-inset md:px-1.5 md:text-xs';
const TEXT =
  'inline-flex items-center text-[11px] leading-tight font-semibold tracking-wide whitespace-nowrap uppercase';

// The internal ``approved`` state deliberately uses "Ready to publish"
// instead of the on-wire "Approved" so it never collides with the
// external EXTERNAL[approved] badge — which also renders green and also
// used to say "Approved". Two green "Approved" badges side-by-side (one
// meaning "your team's reviewer OK'd it, awaiting Publish click", the
// other meaning "Meta/DLT OK'd it, safe to send") consistently misled
// operators into thinking a WA-pending template was ready.
const INTERNAL: Record<TemplateInternalStatus, BadgeDescriptor> = {
  draft: { label: 'Draft', classes: 'bg-surface-2 text-default ring-subtle' },
  in_review: {
    label: 'In review',
    classes: 'bg-amber-500/10 text-amber-700 ring-amber-500/20 dark:text-amber-300',
  },
  approved: {
    label: 'Ready to publish',
    classes: 'bg-emerald-500/10 text-emerald-700 ring-emerald-500/20 dark:text-emerald-300',
  },
  published: {
    label: 'Published',
    classes: 'bg-blue-500/10 text-blue-700 ring-blue-500/20 dark:text-blue-300',
  },
  archived: {
    label: 'Archived',
    classes: 'bg-surface-2 text-muted ring-subtle',
  },
};

const EXTERNAL: Record<TemplateExternalStatus, BadgeDescriptor | null> = {
  // n_a renders nothing — the channel doesn't need external review.
  n_a: null,
  // Labels are single words — the column header "External" already
  // disambiguates, and "Provider approved" was too wide for narrow cells.
  pending: {
    label: 'Pending',
    classes: 'bg-amber-500/10 text-amber-700 ring-amber-500/20 dark:text-amber-300',
  },
  approved: {
    label: 'Approved',
    classes: 'bg-emerald-500/10 text-emerald-700 ring-emerald-500/20 dark:text-emerald-300',
  },
  rejected: {
    label: 'Rejected',
    classes: 'bg-red-500/10 text-red-700 ring-red-500/20 dark:text-red-300',
  },
  paused: {
    label: 'Paused',
    classes: 'bg-orange-500/10 text-orange-700 ring-orange-500/20 dark:text-orange-300',
  },
};

// The library list's merged status. `approved` reads PUBLISHED off
// WhatsApp (see `descriptor`) so "approved by Meta" and "published by
// your team" never share a label.
const DISPLAY: Record<TemplateDisplayStatus, BadgeDescriptor> = {
  draft: { label: 'Draft', classes: 'text-muted' },
  not_submitted: { label: 'Not submitted', classes: 'text-muted' },
  in_review: { label: 'In review', classes: 'text-amber-700 dark:text-amber-300' },
  pending: { label: 'Pending', classes: 'text-amber-700 dark:text-amber-300' },
  approved: { label: 'Approved', classes: 'text-emerald-700 dark:text-emerald-300' },
  rejected: { label: 'Rejected', classes: 'text-red-700 dark:text-red-300' },
  paused: { label: 'Paused', classes: 'text-orange-700 dark:text-orange-300' },
  archived: { label: 'Archived', classes: 'text-faint' },
};

@Component({
  selector: 'app-template-status-badge',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './template-status-badge.component.html',
})
export class TemplateStatusBadgeComponent {
  readonly internal = input<TemplateInternalStatus | null>(null);
  readonly external = input<TemplateExternalStatus | null>(null);
  readonly displayStatus = input<TemplateDisplayStatus | null>(null);
  /** With `displayStatus`: the template's channel (PUBLISHED vs APPROVED). */
  readonly channel = input<TemplateChannel | null>(null);

  /** Campaigns v1 Step 02 — Meta's rejection text, shown as a tooltip
   *  on hover / keyboard focus of a rejected badge. When null (or the
   *  status isn't ``rejected``), the badge renders as before — a
   *  plain non-interactive `<span>` with no tooltip and no aria noise. */
  readonly rejectionReason = input<string | null>(null);

  protected readonly descriptor = computed<BadgeDescriptor | null>(() => {
    const internal = this.internal();
    if (internal) return INTERNAL[internal] ?? null;
    const external = this.external();
    if (external) return EXTERNAL[external];
    const display = this.displayStatus();
    if (!display) return null;
    if (display === 'approved' && this.channel() !== 'whatsapp') {
      return { ...DISPLAY.approved, label: 'Published' };
    }
    return DISPLAY[display];
  });

  /** Full class string — pill for the internal / external modes, uppercase
   *  text for the library's display mode. */
  protected readonly badgeClass = computed(() => {
    const d = this.descriptor();
    if (!d) return '';
    const base = this.displayStatus() && !this.internal() && !this.external() ? TEXT : PILL;
    return `${base} ${d.classes}`;
  });

  /** True when the badge should offer a hover-tooltip: a rejected
   *  external or display status carrying a non-empty reason. */
  protected readonly showRejectionTooltip = computed<boolean>(() => {
    const rejected =
      this.external() === 'rejected' ||
      (!this.external() && !this.internal() && this.displayStatus() === 'rejected');
    if (!rejected) return false;
    const reason = this.rejectionReason();
    return !!reason && reason.trim().length > 0;
  });
}
