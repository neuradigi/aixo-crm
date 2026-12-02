import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';
import { catchError, of } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { Assignees, WorkflowsApiService } from '../../workflows-api.service';
import { CanvasNode } from '../canvas-state.service';

type PoolKind = 'role' | 'users';

const TARGET_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'lead.assigned_to_id', label: 'Lead owner' },
  { value: 'contact.assigned_to_id', label: 'Contact owner' },
];

const HOW_IT_PICKS: Record<string, string> = {
  round_robin: 'They take turns, in a fixed order.',
  least_loaded: 'It goes to whoever has the fewest open leads.',
};

/**
 * Assignment steps (`routing.round_robin` / `least_loaded` /
 * `specific_user`) — pick a role or people (round robin, least loaded)
 * or one person (specific), and which owner field to set. Saves the
 * engine's contract: `{pool: {kind: 'role', role_id} | {kind: 'users',
 * user_ids}, target}` or `{user_id, target}`. Roles and people come from
 * `GET /workflows/assignees` (active members only); a saved pick that's
 * no longer there is shown as such.
 */
@Component({
  selector: 'app-routing-editor',
  standalone: true,
  imports: [LucideAngularModule, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './routing-editor.component.html',
})
export class RoutingEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly targetOptions = TARGET_OPTIONS;

  private readonly assignees = toSignal(
    inject(WorkflowsApiService)
      .listAssignees()
      .pipe(catchError(() => of<Assignees>({ roles: [], users: [] }))),
    { initialValue: null },
  );
  readonly loaded = computed(() => this.assignees() !== null);
  readonly roleOptions = computed<MobileSelectOption[]>(() =>
    (this.assignees()?.roles ?? []).map((r) => ({ value: r.id, label: r.name })),
  );
  readonly userOptions = computed<MobileSelectOption[]>(() =>
    (this.assignees()?.users ?? []).map((u) => ({
      value: u.id,
      label: u.name,
      description: u.email ?? undefined,
    })),
  );

  readonly mode = computed(() => this.node().type.replace('routing.', ''));
  readonly isSpecific = computed(() => this.mode() === 'specific_user');
  readonly howItPicks = computed(() => HOW_IT_PICKS[this.mode()] ?? '');

  private readonly pool = computed<Record<string, unknown> | null>(() => {
    const pool = this.node().config?.['pool'];
    return typeof pool === 'object' && pool !== null ? (pool as Record<string, unknown>) : null;
  });
  /** A pool saved in the old text form ("role:Sales") — shown, not editable. */
  readonly legacyPool = computed(() => {
    const pool = this.node().config?.['pool'];
    return typeof pool === 'string' ? pool : null;
  });
  readonly poolKind = computed<PoolKind>(() =>
    this.pool()?.['kind'] === 'users' ? 'users' : 'role',
  );
  readonly roleId = computed(() => (this.pool()?.['role_id'] as string | undefined) ?? '');
  readonly userIds = computed<string[]>(() => {
    const ids = this.pool()?.['user_ids'];
    return Array.isArray(ids) ? ids.map(String) : [];
  });
  readonly userId = computed(() => (this.node().config?.['user_id'] as string | undefined) ?? '');
  readonly target = computed(
    () => (this.node().config?.['target'] as string | undefined) ?? 'lead.assigned_to_id',
  );

  readonly problem = computed<string | null>(() => {
    if (this.isSpecific()) {
      if (!this.userId()) return 'Pick the person.';
      return this.isKnownUser(this.userId()) ? null : 'That person is no longer in your team.';
    }
    if (this.poolKind() === 'users') {
      if (this.userIds().length === 0) return 'Add at least one person.';
      return this.userIds().every((id) => this.isKnownUser(id))
        ? null
        : 'Someone picked is no longer in your team.';
    }
    if (!this.roleId()) return 'Pick a role.';
    return this.isKnownRole(this.roleId()) ? null : 'That role no longer exists.';
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  isKnownUser(id: string): boolean {
    return !this.loaded() || this.userOptions().some((o) => o.value === id);
  }

  isKnownRole(id: string): boolean {
    return !this.loaded() || this.roleOptions().some((o) => o.value === id);
  }

  userLabel(id: string): string {
    return this.userOptions().find((o) => o.value === id)?.label ?? 'No longer in your team';
  }

  remainingUsers(): MobileSelectOption[] {
    const picked = new Set(this.userIds());
    return this.userOptions().filter((o) => !picked.has(o.value));
  }

  /** A pool still being filled saves without its pick (a draft may
   *  wait for it; going live needs it). */
  setPoolKind(kind: PoolKind): void {
    if (kind === this.poolKind() && this.pool()) return;
    this.configChange.emit({ pool: { kind } });
  }

  setRole(roleId: string): void {
    this.configChange.emit({ pool: { kind: 'role', role_id: roleId } });
  }

  addUser(userId: string): void {
    if (!userId || this.userIds().includes(userId)) return;
    this.emitPeople([...this.userIds(), userId]);
  }

  removeUser(userId: string): void {
    this.emitPeople(this.userIds().filter((id) => id !== userId));
  }

  private emitPeople(userIds: string[]): void {
    this.configChange.emit({
      pool: userIds.length ? { kind: 'users', user_ids: userIds } : { kind: 'users' },
    });
  }

  setUser(userId: string): void {
    this.configChange.emit({ user_id: userId });
  }

  setTarget(target: string): void {
    this.configChange.emit({ target });
  }
}
