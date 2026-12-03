/**
 * Form tag rules editor (lead-tag-nurture Step 8).
 *
 * The tags an inbound form gives each lead's person: fixed tags, plus
 * tags from answers — a choice question maps each option to tags, a
 * typed question uses keyword rows with a fallback. Shared by the Meta /
 * Google field-mapping modal and the website widget editor; the host
 * owns saving (`rulesChange` emits a new copy on every edit).
 *
 * Mirrors `leads.schemas.TagRules`; `cleanTagRules` drops half-filled
 * rows before a save so the server never sees an incomplete one.
 */
import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';

import { injectContactTagSuggestions } from '../../contacts/contact-tag-suggestions';
import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../shared/forms/mobile-select.component';
import { TagInputComponent } from '../../shared/forms/tag-input.component';
import { AnswerTagRule, FormQuestion, TagRules } from './integrations-api.service';

/** Server limits (`leads.schemas`). */
export const TAG_RULE_LIMITS = {
  fixed: 10,
  answers: 20,
  choices: 50,
  keywords: 20,
  words: 20,
  tags: 5,
} as const;

/** A stored (possibly empty `{}`) rules value as a full `TagRules`. */
export function toTagRules(raw: Partial<TagRules> | null | undefined): TagRules {
  return {
    fixed: [...(raw?.fixed ?? [])],
    answers: (raw?.answers ?? []).map((rule) => ({
      question_key: rule.question_key ?? '',
      mode: rule.mode ?? 'keywords',
      choices: [...(rule.choices ?? [])],
      keywords: [...(rule.keywords ?? [])],
      fallback_tags: [...(rule.fallback_tags ?? [])],
    })),
  };
}

/** `rules` without half-filled rows: no question picked, an empty
 *  option, or a keyword row missing its words or tags. */
export function cleanTagRules(rules: TagRules): TagRules {
  return {
    fixed: rules.fixed,
    answers: rules.answers
      .filter((rule) => rule.question_key)
      .map((rule) => ({
        ...rule,
        choices:
          rule.mode === 'choice' ? rule.choices.filter((row) => row.answer.trim() !== '') : [],
        keywords:
          rule.mode === 'keywords'
            ? rule.keywords.filter((row) => row.words.length > 0 && row.tags.length > 0)
            : [],
        fallback_tags: rule.mode === 'keywords' ? rule.fallback_tags : [],
      })),
  };
}

@Component({
  selector: 'app-tag-rules-editor',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormsModule, LucideAngularModule, MobileSelectComponent, TagInputComponent],
  templateUrl: './tag-rules-editor.component.html',
})
export class TagRulesEditorComponent {
  readonly rules = input.required<TagRules>();
  /** The form's questions — a choice question carries its options. */
  readonly questions = input<ReadonlyArray<FormQuestion>>([]);
  readonly disabled = input(false);
  readonly rulesChange = output<TagRules>();

  protected readonly limits = TAG_RULE_LIMITS;
  protected readonly tagVocabulary = injectContactTagSuggestions();

  protected readonly questionOptions = computed<MobileSelectOption[]>(() =>
    this.questions().map((q) => ({
      value: q.key,
      label: q.label,
      description: q.options.length > 0 ? `${q.options.length} options` : 'Typed answer',
    })),
  );

  protected readonly modeOptions: ReadonlyArray<MobileSelectOption> = [
    { value: 'choice', label: 'Each option adds tags' },
    { value: 'keywords', label: 'Keywords in the answer add tags' },
  ];

  /** The question's options; empty for a typed question or an unknown key. */
  protected optionsFor(key: string): string[] {
    return this.questions().find((q) => q.key === key)?.options ?? [];
  }

  protected isKnownQuestion(key: string): boolean {
    return key === '' || this.questions().some((q) => q.key === key);
  }

  // --- fixed tags ---------------------------------------------------------

  protected setFixed(tags: string[]): void {
    this.rulesChange.emit({ ...this.rules(), fixed: tags });
  }

  // --- answer rules -------------------------------------------------------

  protected addRule(): void {
    const blank: AnswerTagRule = {
      question_key: '',
      mode: 'keywords',
      choices: [],
      keywords: [],
      fallback_tags: [],
    };
    this.setAnswers([...this.rules().answers, blank]);
  }

  protected removeRule(index: number): void {
    this.setAnswers(this.rules().answers.filter((_, i) => i !== index));
  }

  /** Picking a question resets the rule: options pre-fill choice rows,
   *  a typed question starts in keywords mode. */
  protected setQuestion(index: number, key: string): void {
    const options = this.optionsFor(key);
    this.patchRule(index, {
      question_key: key,
      mode: options.length > 0 ? 'choice' : 'keywords',
      choices: options.map((answer) => ({ answer, tags: [] })),
      keywords: [],
      fallback_tags: [],
    });
  }

  protected setMode(index: number, mode: string): void {
    const rule = this.rules().answers[index];
    const choices =
      mode === 'choice' && rule.choices.length === 0
        ? this.optionsFor(rule.question_key).map((answer) => ({ answer, tags: [] }))
        : rule.choices;
    this.patchRule(index, { mode: mode === 'choice' ? 'choice' : 'keywords', choices });
  }

  protected setChoiceAnswer(index: number, row: number, answer: string): void {
    this.patchChoices(index, (rows) => rows.map((r, i) => (i === row ? { ...r, answer } : r)));
  }

  protected setChoiceTags(index: number, row: number, tags: string[]): void {
    this.patchChoices(index, (rows) => rows.map((r, i) => (i === row ? { ...r, tags } : r)));
  }

  protected addChoice(index: number): void {
    this.patchChoices(index, (rows) => [...rows, { answer: '', tags: [] }]);
  }

  protected removeChoice(index: number, row: number): void {
    this.patchChoices(index, (rows) => rows.filter((_, i) => i !== row));
  }

  protected setKeywordWords(index: number, row: number, words: string[]): void {
    this.patchKeywords(index, (rows) => rows.map((r, i) => (i === row ? { ...r, words } : r)));
  }

  protected setKeywordTags(index: number, row: number, tags: string[]): void {
    this.patchKeywords(index, (rows) => rows.map((r, i) => (i === row ? { ...r, tags } : r)));
  }

  protected addKeyword(index: number): void {
    this.patchKeywords(index, (rows) => [...rows, { words: [], tags: [] }]);
  }

  protected removeKeyword(index: number, row: number): void {
    this.patchKeywords(index, (rows) => rows.filter((_, i) => i !== row));
  }

  protected setFallback(index: number, tags: string[]): void {
    this.patchRule(index, { fallback_tags: tags });
  }

  // --- internals ----------------------------------------------------------

  private patchChoices(
    index: number,
    change: (rows: AnswerTagRule['choices']) => AnswerTagRule['choices'],
  ): void {
    this.patchRule(index, { choices: change(this.rules().answers[index].choices) });
  }

  private patchKeywords(
    index: number,
    change: (rows: AnswerTagRule['keywords']) => AnswerTagRule['keywords'],
  ): void {
    this.patchRule(index, { keywords: change(this.rules().answers[index].keywords) });
  }

  private patchRule(index: number, change: Partial<AnswerTagRule>): void {
    this.setAnswers(
      this.rules().answers.map((rule, i) => (i === index ? { ...rule, ...change } : rule)),
    );
  }

  private setAnswers(answers: AnswerTagRule[]): void {
    this.rulesChange.emit({ ...this.rules(), answers });
  }
}
