import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { LucideAngularModule } from 'lucide-angular';

import type { StaffListItem } from '../../staff/staff-api.service';
import type { TemplateRead } from '../templates-api.service';

/**
 * The editor's attribution bar: version, author, last update and latest
 * reviewer, so the reviewing operator knows at a glance who to talk to.
 *
 * templates-page-refresh Step 11 — the library list dropped its Created
 * by / Approved by / Updated / version columns, so this bar carries them:
 * the version is always shown, and "Updated <date>" is shown even when the
 * creator made the last edit ("by <name>" only when someone else did).
 */
@Component({
  selector: 'app-template-attribution',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DatePipe, LucideAngularModule],
  templateUrl: './template-attribution.component.html',
})
export class TemplateAttributionComponent {
  readonly template = input.required<TemplateRead>();
  /** Org staff by user id — names for the creator / editor / reviewer. */
  readonly staffById = input<ReadonlyMap<string, StaffListItem>>(new Map());

  protected name(userId: string | null): string {
    if (!userId) return '—';
    return this.staffById().get(userId)?.full_name ?? '—';
  }

  /** The last edit was someone other than the creator. */
  protected readonly editedBySomeoneElse = computed(() => {
    const t = this.template();
    return !!t.updated_by_user_id && t.updated_by_user_id !== t.created_by_user_id;
  });

  /** Latest approve / publish / reject on the review trail, if any. */
  protected readonly review = computed<{ label: string; rejected: boolean } | null>(() => {
    const t = this.template();
    const action = t.last_reviewed_action;
    if (!t.last_reviewed_by_user_id) return null;
    if (action === 'reject') return { label: 'Rejected', rejected: true };
    if (action === 'approve' || action === 'publish') return { label: 'Approved', rejected: false };
    return null;
  });
}
