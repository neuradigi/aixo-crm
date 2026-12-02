import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { toObservable, toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { catchError, map, of, startWith, switchMap } from 'rxjs';

import {
  MobileSelectComponent,
  MobileSelectOption,
} from '../../../shared/forms/mobile-select.component';
import { TemplateRead, TemplatesApiService } from '../../../templates/templates-api.service';

/** The send steps with a template picker (engine `SEND_STEP_CHANNELS`). */
export type SendChannel = 'email' | 'whatsapp' | 'sms';

const CHANNEL_LABELS: Readonly<Record<SendChannel, string>> = {
  email: 'email',
  whatsapp: 'Meta-approved WhatsApp',
  sms: 'SMS',
};

/** The picker's page cap. */
const TEMPLATE_PAGE = 200;

/**
 * Template picker for a send step — the templates the engine's
 * `send_blocker` lets through (D13): the step's channel, published and
 * turned on, and for WhatsApp Meta-approved with every value fillable
 * (one that needs typed-in values is listed but can't be picked). A
 * saved template that's no longer among them is named, and
 * `unusableChange` tells the editor so the step can't go live.
 */
@Component({
  selector: 'app-send-template-picker',
  standalone: true,
  imports: [RouterLink, MobileSelectComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (options(); as opts) {
      @if (opts.length === 0) {
        <div
          class="rounded border border-amber-500/20 bg-amber-500/10 px-2 py-1.5 text-[11px] text-amber-600 dark:text-amber-400"
        >
          No {{ channelLabel() }} templates ready to send yet.
          <a routerLink="/user/templates/new" class="font-medium underline">Create one</a>
          first.
        </div>
      } @else {
        <crm-mobile-select
          [options]="opts"
          [value]="value()"
          [searchable]="opts.length > 8"
          placeholder="Pick a template"
          ariaLabel="Template"
          (valueChange)="valueChange.emit($event)"
        />
      }
      @if (unusable()) {
        <p class="mt-1 text-[10px] text-amber-600 dark:text-amber-400">
          The picked template can't be sent any more — it was archived, turned off, lost its
          approval or needs typed-in values. Pick another.
        </p>
      }
    } @else {
      <p class="text-[11px] italic text-faint">Loading templates…</p>
    }
  `,
})
export class SendTemplatePickerComponent {
  private readonly api = inject(TemplatesApiService);

  readonly channel = input.required<SendChannel>();
  readonly value = input<string>('');
  readonly valueChange = output<string>();
  readonly unusableChange = output<boolean>();

  readonly channelLabel = computed(() => CHANNEL_LABELS[this.channel()]);

  /** Published, turned-on templates of the channel; `null` while loading. */
  private readonly templates = toSignal(
    toObservable(this.channel).pipe(
      switchMap((channel) =>
        this.api
          .list({
            channel,
            internal_status: 'published',
            is_active: true,
            ...(channel === 'whatsapp' ? { external_status: 'approved' as const } : {}),
            limit: TEMPLATE_PAGE,
          })
          .pipe(
            map((page) => page.items),
            catchError(() => of<TemplateRead[]>([])),
            startWith(null),
          ),
      ),
    ),
    { initialValue: null },
  );

  readonly options = computed<MobileSelectOption[] | null>(() => {
    const whatsapp = this.channel() === 'whatsapp';
    return (
      this.templates()?.map((t) => {
        const needsValues = whatsapp && this.needsValues(t);
        return {
          value: t.id,
          label: whatsapp ? `${t.name} · ${t.language}` : t.name,
          description: needsValues
            ? 'Has values only a person can fill in'
            : (t.subject ?? undefined),
          disabled: needsValues,
        };
      }) ?? null
    );
  });

  /** The saved template isn't one the step can send. */
  readonly unusable = computed<boolean>(() => {
    const id = this.value();
    const options = this.options();
    return !!id && !!options && !options.some((o) => o.value === id && !o.disabled);
  });

  constructor() {
    effect(() => this.unusableChange.emit(this.unusable()));
  }

  private needsValues(template: TemplateRead): boolean {
    return template.auto_send_blocker === 'template_needs_values';
  }
}
