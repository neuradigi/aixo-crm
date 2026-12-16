import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';

import { injectContactTagSuggestions } from '../../../contacts/contact-tag-suggestions';
import { ConditionAst } from '../../../shared/condition-builder/condition-ast';
import { ConditionBuilderComponent } from '../../../shared/condition-builder/condition-builder.component';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { TagInputComponent } from '../../../shared/forms/tag-input.component';
import {
  CustomEventTypeOption,
  WorkflowReEnrollment,
  WorkflowsApiService,
} from '../../workflows-api.service';
import { DEFAULT_LEAD_STOP_RULES, StopRuleOption, stopRulesFor } from '../../stop-rules';
import { CanvasNode, CanvasStateService } from '../canvas-state.service';
import { conditionFieldsFor } from './condition-fields';
import { EVENT_TYPES } from './editor-contract';

/** Custom events publish on the bus as `custom.<event_key>`. */
const CUSTOM_EVENT_PREFIX = 'custom.';

const LEAD_TAGGED = 'lead.tagged';

type ConditionLeaf = { path: string; op: string; value?: unknown };

/** The "Tag is any of" rule a "Lead tagged" trigger starts on. */
function isStartTagRule(node: unknown): node is ConditionLeaf {
  if (typeof node !== 'object' || node === null) return false;
  const leaf = node as Record<string, unknown>;
  return leaf['path'] === 'tag' && leaf['op'] === 'in';
}

/** Tags in the trigger's start rule (top level, or one of an `all`). */
function startTagsOf(ast: ConditionAst | null): string[] {
  const rule = isStartTagRule(ast)
    ? ast
    : ast && 'all' in ast
      ? ast.all.find(isStartTagRule)
      : undefined;
  const value = rule?.value;
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

/** `ast` without its start rule — the extra filters the Conditions
 *  builder edits under the tags box. */
function withoutStartTags(ast: ConditionAst | null): ConditionAst | null {
  if (!ast || isStartTagRule(ast)) return null;
  if (!('all' in ast)) return ast;
  const rest = ast.all.filter((n) => !isStartTagRule(n));
  if (rest.length === 0) return null;
  return rest.length === 1 ? rest[0] : { all: rest };
}

/** `ast` with its start rule set to `tags` — first, ANDed with any other
 *  conditions the user added below. */
function withStartTags(ast: ConditionAst | null, tags: string[]): ConditionAst {
  const rule: ConditionAst = { path: 'tag', op: 'in', value: tags };
  if (!ast || Object.keys(ast).length === 0 || isStartTagRule(ast)) return { all: [rule] };
  if ('all' in ast) return { all: [rule, ...ast.all.filter((n) => !isStartTagRule(n))] };
  return { all: [rule, ast] };
}

/** The re-enrolment choices. A `lead.*` trigger counts per lead (the
 *  engine dedupes on the lead), so a person's new lead starts it again;
 *  every other trigger counts per contact. */
function reEnrollmentOptionsFor(perLead: boolean): Array<{
  value: WorkflowReEnrollment;
  label: string;
  description: string;
}> {
  return [
    {
      value: 'once',
      label: perLead ? 'Once per lead' : 'Once per contact',
      description: perLead
        ? 'Each lead goes through this workflow once. A new lead from the same person starts it again.'
        : 'A contact who already went through this workflow won’t re-enrol.',
    },
    {
      value: 'daily',
      label: 'Up to once per day',
      description: perLead
        ? 'The same lead can start it again the next day.'
        : 'A contact can re-enrol the next day.',
    },
    {
      value: 'never',
      label: 'Always allow',
      description: 'No re-enrolment guard — every event fires.',
    },
  ];
}

/**
 * Trigger node editor. Operator picks:
 *   - `event_type` from the catalogue (Step-5 backend's `EVENT_DESCRIPTIONS`).
 *   - the workflow's re-enrolment rule (edited through canvas state and
 *     saved on the workflow — the engine reads it there, not from the
 *     trigger step).
 *   - `conditions` — engine condition AST, edited with the shared
 *     condition builder over the event's fields
 *     (`GET /workflows/condition-fields`); without them every event of
 *     that type fires.
 *
 * Valid when `event_type` is set to an event something fires (events
 * marked `unavailable` are hidden from the picker). Conditions are optional but
 * recommended (without them, every event of the chosen type fires).
 */

@Component({
  selector: 'app-trigger-editor',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    ConditionBuilderComponent,
    MobileSelectComponent,
    TagInputComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './trigger-editor.component.html',
})
export class TriggerEditorComponent {
  private readonly api = inject(WorkflowsApiService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly state = inject(CanvasStateService);

  readonly node = input.required<CanvasNode>();
  readonly configChange = output<Record<string, unknown>>();
  readonly validityChange = output<boolean>();

  readonly eventTypes = EVENT_TYPES;

  /** "Stop this sequence when…" options that fit this trigger
   *  (workflow-level, saved with the workflow — `stop-rules.ts`). */
  readonly stopRuleOptions = computed<StopRuleOption[]>(() =>
    this.eventType() ? stopRulesFor(this.eventType()) : [],
  );

  isStopRuleOn(key: string): boolean {
    return this.state.stopRules().includes(key);
  }

  toggleStopRule(key: string): void {
    const current = this.state.stopRules();
    this.state.setStopRules(
      current.includes(key) ? current.filter((k) => k !== key) : [...current, key],
    );
  }
  readonly reEnrollmentOptions = computed(() =>
    reEnrollmentOptionsFor(this.eventType().startsWith('lead.')),
  );

  /** Org-defined events fetched from `GET /workflows/custom-event-types`.
   *  Populated once on component init; a network error leaves the list
   *  empty so built-in events remain pickable. */
  private readonly customEvents = signal<readonly CustomEventTypeOption[]>([]);

  /** True once the custom-event list has arrived. Until then a stored
   *  `custom.*` trigger can't be told apart from a deleted one. */
  private readonly customEventsLoaded = signal(false);

  /** A stored `custom.*` trigger with no live event behind it. */
  private readonly isDeletedCustomEvent = computed(() => {
    const current = this.eventType();
    return (
      current.startsWith(CUSTOM_EVENT_PREFIX) &&
      this.customEventsLoaded() &&
      !this.customEvents().some((c) => c.event_type === current)
    );
  });

  /** `<crm-mobile-select>` needs a `{value, label}` list. Merge the
   *  static built-in catalog with the org's custom events (fetched at
   *  init). Custom events publish on the bus as `custom.<key>` and
   *  route into the workflow matcher via the wildcard subscription;
   *  their key is never shown — they read "<name> (custom event)".
   *
   *  Safety net: if the stored `event_type` isn't in either list
   *  (e.g. a seeded workflow uses a specialised event, or a custom
   *  event was deleted after the workflow was saved), append a
   *  synthetic option so the picker still shows the current value
   *  instead of the "— pick an event —" placeholder. A `custom.*` value
   *  reads "Deleted event" (or "Custom event" while the list loads). */
  readonly eventTypeOptions = computed<ReadonlyArray<MobileSelectOption>>(() => {
    const current = this.eventType();
    // Events nothing fires yet are hidden — except the one this
    // trigger already uses, so it still shows (flagged below).
    const base: MobileSelectOption[] = EVENT_TYPES.filter(
      (e) => !e.unavailable || e.type === current,
    ).map((e) => ({
      value: e.type,
      label: `${e.label} (${e.type})`,
    }));
    for (const c of this.customEvents()) {
      base.push({ value: c.event_type, label: `${c.label} (custom event)` });
    }
    if (
      current &&
      !EVENT_TYPES.some((e) => e.type === current) &&
      !this.customEvents().some((c) => c.event_type === current)
    ) {
      let label = current;
      if (current.startsWith(CUSTOM_EVENT_PREFIX)) {
        label = this.customEventsLoaded() ? 'Deleted event' : 'Custom event';
      }
      base.push({ value: current, label });
    }
    return base;
  });

  /** Description rendered under the picker. Falls back through the
   *  static catalog first, then the fetched custom events, so custom
   *  events get their org-supplied description under the picker. */
  readonly selectedEventDescription = computed<string>(() => {
    const current = this.eventType();
    if (!current) return '';
    const builtin = EVENT_TYPES.find((e) => e.type === current);
    if (builtin) return builtin.description;
    if (this.isDeletedCustomEvent()) {
      return 'This custom event was deleted, so this workflow no longer starts. Pick another event.';
    }
    const custom = this.customEvents().find((c) => c.event_type === current);
    return custom?.description ?? '';
  });

  /** Why the chosen built-in event can't start this workflow (nothing
   *  fires it yet). Shown in red; the workflow can't be published. */
  readonly unavailableReason = computed<string | null>(
    () => EVENT_TYPES.find((e) => e.type === this.eventType())?.unavailable ?? null,
  );

  readonly reEnrollmentSelectOptions = computed<ReadonlyArray<MobileSelectOption>>(() =>
    this.reEnrollmentOptions().map((opt) => ({ value: opt.value, label: opt.label })),
  );

  readonly eventType = computed<string>(() => (this.node().config?.['event_type'] as string) ?? '');

  readonly reEnrollmentRule = this.state.reEnrollmentRule;

  readonly conditions = computed<ConditionAst | null>(
    () => (this.node().config?.['conditions'] as ConditionAst | null) ?? null,
  );

  /** The fields this event's conditions can test (none for custom
   *  events — their payload isn't catalogued) and their value lists. */
  private readonly conditionSource = conditionFieldsFor(this.api, this.eventType);
  readonly conditionFields = this.conditionSource.fields;
  readonly loadConditionOptions = this.conditionSource.loadOptions;

  constructor() {
    effect(() => {
      const valid = this.eventType().length > 0 && !this.unavailableReason();
      this.validityChange.emit(valid);
    });
    this.api
      .listCustomEventTypes()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (entries) => {
          this.customEvents.set(entries);
          this.customEventsLoaded.set(true);
        },
        error: () => this.customEvents.set([]),
      });
  }

  /** "Lead tagged" starts on the tags the user picks. */
  readonly isLeadTagged = computed(() => this.eventType() === LEAD_TAGGED);
  /** The tags a "Lead tagged" workflow starts on. */
  readonly startTags = computed(() => startTagsOf(this.conditions()));
  /** What the Conditions builder shows: for "Lead tagged" the tags live
   *  in their own box above, so the builder edits only the extra filters. */
  readonly builderConditions = computed(() =>
    this.isLeadTagged() ? withoutStartTags(this.conditions()) : this.conditions(),
  );
  readonly builderFields = computed(() =>
    this.isLeadTagged()
      ? this.conditionFields().filter((field) => field.path !== 'tag')
      : this.conditionFields(),
  );
  protected readonly tagVocabulary = injectContactTagSuggestions();

  onStartTagsChange(tags: string[]): void {
    this.configChange.emit({ conditions: withStartTags(this.conditions(), tags) });
  }

  onEventTypeChange(value: string): void {
    const patch: Record<string, unknown> = { event_type: value };
    // Start "Lead tagged" with an empty "Tag is any of" rule to fill in —
    // it can't go live until it names a tag.
    const current = this.conditions();
    if (value === LEAD_TAGGED && (!current || Object.keys(current).length === 0)) {
      patch['conditions'] = { all: [{ path: 'tag', op: 'in', value: [] }] };
    }
    this.configChange.emit(patch);
    this.preTickLeadStopRules(value);
  }

  /** A lead trigger with no stop rules yet gets Won / Lost ticked (minus
   *  any that equal the trigger). Only on picking the trigger, so an
   *  untick sticks. */
  private preTickLeadStopRules(eventType: string): void {
    if (!eventType.startsWith('lead.') || this.state.stopRules().length > 0) return;
    const allowed = new Set(stopRulesFor(eventType).map((rule) => rule.key));
    this.state.setStopRules(DEFAULT_LEAD_STOP_RULES.filter((key) => allowed.has(key)));
  }

  onReEnrollmentChange(value: WorkflowReEnrollment): void {
    this.state.setReEnrollmentRule(value);
  }

  onConditionsChange(conditions: ConditionAst | null): void {
    this.configChange.emit({
      conditions: this.isLeadTagged() ? withStartTags(conditions, this.startTags()) : conditions,
    });
  }
}
