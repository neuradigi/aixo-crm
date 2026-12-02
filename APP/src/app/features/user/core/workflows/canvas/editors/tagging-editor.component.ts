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
import { FormsModule } from '@angular/forms';
import { catchError, map, of } from 'rxjs';

import { injectContactTagSuggestions } from '../../../contacts/contact-tag-suggestions';
import { ContactGroupsApiService } from '../../../contacts/groups/groups-api.service';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { TagInputComponent } from '../../../shared/forms/tag-input.component';
import { CanvasNode } from '../canvas-state.service';

const SCORE_MODE_OPTIONS: ReadonlyArray<MobileSelectOption> = [
  { value: 'set', label: 'Set to literal' },
  { value: 'add', label: 'Add delta' },
  { value: 'subtract', label: 'Subtract delta' },
];

/** Groups listed per page; a picker over more is a search. */
const GROUP_PAGE = 200;

/**
 * The `tagging.*` steps. Tags (`add_tag` / `remove_tag`) are picked
 * from the company's tag vocabulary or typed new (`crm-tag-input`, one
 * tag); groups (`add_to_list` / `remove_from_list`) from its **static**
 * contact groups — a dynamic group's members come from its filter, so
 * they can't be set by hand. Saves the engine's `TagConfig` (`tag`) /
 * `GroupMembershipConfig` (`group_id`). `set_lead_score` keeps its
 * inputs (the step is unavailable: scoring rules overwrite it).
 */
@Component({
  selector: 'app-tagging-editor',
  standalone: true,
  imports: [FormsModule, MobileSelectComponent, TagInputComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './tagging-editor.component.html',
})
export class TaggingEditorComponent {
  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly scoreModeOptions = SCORE_MODE_OPTIONS;
  readonly tagSuggestions = injectContactTagSuggestions();

  readonly type = computed(() => this.node().type);
  readonly isTag = computed(
    () => this.type() === 'tagging.add_tag' || this.type() === 'tagging.remove_tag',
  );
  readonly isList = computed(
    () => this.type() === 'tagging.add_to_list' || this.type() === 'tagging.remove_from_list',
  );
  readonly isScore = computed(() => this.type() === 'tagging.set_lead_score');

  readonly tag = computed<string>(() => (this.node().config?.['tag'] as string) ?? '');
  readonly tagList = computed(() => (this.tag() ? [this.tag()] : []));
  readonly groupId = computed<string>(() => (this.node().config?.['group_id'] as string) ?? '');
  readonly scoreMode = computed<string>(() => (this.node().config?.['mode'] as string) ?? 'set');
  readonly scoreValue = computed<number>(() => (this.node().config?.['value'] as number) ?? 0);

  /** Static groups; `null` while loading. */
  readonly groupOptions = toSignal(
    inject(ContactGroupsApiService)
      .list(1, GROUP_PAGE)
      .pipe(
        map((page) =>
          page.items
            .filter((group) => !group.is_dynamic)
            .map<MobileSelectOption>((group) => ({
              value: group.id,
              label: group.name,
              description:
                group.member_count === null ? undefined : `${group.member_count} contacts`,
            })),
        ),
        catchError(() => of<MobileSelectOption[]>([])),
      ),
    { initialValue: null },
  );

  readonly problem = computed<string | null>(() => {
    if (this.isTag() && !this.tag()) return 'Pick or type a tag.';
    if (this.isList()) {
      if (!this.groupId()) return 'Pick a group.';
      const groups = this.groupOptions();
      if (groups && !groups.some((g) => g.value === this.groupId())) {
        return 'That group is gone or isn’t a static group.';
      }
    }
    if (this.isScore() && !Number.isFinite(this.scoreValue())) return 'Enter a number.';
    return null;
  });

  constructor() {
    effect(() => this.validityChange.emit(this.problem() === null));
  }

  onTagsChange(tags: string[] | null): void {
    this.configChange.emit({ tag: tags?.[0] ?? '' });
  }
  onGroupChange(groupId: string): void {
    this.configChange.emit({ group_id: groupId });
  }
  onScoreModeChange(v: string): void {
    this.configChange.emit({ mode: v });
  }
  onScoreValueChange(v: number): void {
    this.configChange.emit({ value: Number.isFinite(v) ? v : 0 });
  }
}
