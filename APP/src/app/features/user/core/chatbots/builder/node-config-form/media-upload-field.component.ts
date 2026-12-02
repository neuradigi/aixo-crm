import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  EventEmitter,
  Input,
  OnChanges,
  Output,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { LucideAngularModule } from 'lucide-angular';

import { extractApiError } from '@core/services/api-error.util';

import { ChatbotMedia, ChatbotsApiService } from '../../chatbots-api.service';

/** What the Media Button config keeps in `header_media`. Bots saved
 *  before uploads existed carry a pasted `media_id` instead of a key. */
export interface HeaderMedia {
  type: ChatbotMedia['type'];
  file_key?: string;
  filename?: string;
  mime_type?: string;
  media_id?: string;
}

/** MIME types WhatsApp accepts per media kind (mirrors the backend). */
const ACCEPT = [
  'image/jpeg',
  'image/png',
  'video/mp4',
  'video/3gpp',
  'application/pdf',
  'application/msword',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  'application/vnd.ms-excel',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  'application/vnd.ms-powerpoint',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  'text/plain',
  'text/csv',
].join(',');

const KIND_ICON: Record<HeaderMedia['type'], string> = {
  image: 'image',
  video: 'video',
  document: 'file-text',
};

/**
 * Media Button header picker — upload an image / video / document
 * instead of pasting a WhatsApp media id. Shows a thumbnail for images
 * (fetched with auth, since bot media is private) and the file name for
 * the rest, with Replace / Remove.
 */
@Component({
  selector: 'app-media-upload-field',
  standalone: true,
  imports: [LucideAngularModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <input
      #fileInput
      type="file"
      class="hidden"
      [accept]="accept"
      (change)="onFile(fileInput)"
      aria-label="Choose a file"
    />

    @if (media(); as m) {
      <div class="flex items-center gap-2.5 p-2 border border-subtle bg-app rounded-md">
        <div
          class="w-12 h-12 flex-shrink-0 rounded bg-surface-2 overflow-hidden flex items-center justify-center text-muted"
        >
          @if (previewUrl(); as url) {
            <img [src]="url" alt="" class="w-full h-full object-cover" />
          } @else {
            <lucide-icon [name]="iconFor(m.type)" size="18"></lucide-icon>
          }
        </div>
        <div class="flex-1 min-w-0">
          @if (m.file_key) {
            <p class="text-xs text-default truncate" [title]="m.filename ?? ''">
              {{ m.filename || 'Uploaded file' }}
            </p>
            <p class="text-[10px] text-muted capitalize">{{ m.type }}</p>
          } @else {
            <p class="text-xs text-default truncate">WhatsApp media ID {{ m.media_id }}</p>
            <p class="text-[10px] text-amber-600 dark:text-amber-400">
              Old setup — these IDs expire. Upload the file instead.
            </p>
          }
        </div>
        <button
          type="button"
          (click)="fileInput.click()"
          [disabled]="uploading()"
          class="p-1.5 rounded hover:bg-surface-2 text-muted hover:text-default disabled:opacity-50"
          title="Replace file"
          aria-label="Replace file"
        >
          <lucide-icon name="refresh-cw" size="13"></lucide-icon>
        </button>
        <button
          type="button"
          (click)="remove()"
          [disabled]="uploading()"
          class="p-1.5 rounded hover:bg-red-500/10 text-muted hover:text-red-500 disabled:opacity-50"
          title="Remove file"
          aria-label="Remove file"
        >
          <lucide-icon name="trash-2" size="13"></lucide-icon>
        </button>
      </div>
    } @else {
      <button
        type="button"
        (click)="fileInput.click()"
        [disabled]="uploading()"
        class="w-full flex flex-col items-center justify-center gap-1 px-3 py-4 text-xs text-muted bg-app border border-dashed border-subtle rounded-md hover:border-accent hover:text-default transition-colors disabled:opacity-60"
      >
        @if (uploading()) {
          <lucide-icon name="loader-2" size="16" class="animate-spin"></lucide-icon>
          Uploading…
        } @else {
          <lucide-icon name="upload-cloud" size="18"></lucide-icon>
          <span class="font-medium text-default">Upload image, video or document</span>
        }
      </button>
    }

    @if (error(); as err) {
      <p class="mt-1 text-[10px] text-red-600 dark:text-red-400">{{ err }}</p>
    }
  `,
})
export class MediaUploadFieldComponent implements OnChanges {
  private readonly api = inject(ChatbotsApiService);
  private readonly destroyRef = inject(DestroyRef);

  @Input() value: unknown = null;
  @Output() readonly valueChange = new EventEmitter<HeaderMedia | null>();

  readonly accept = ACCEPT;
  readonly media = signal<HeaderMedia | null>(null);
  readonly previewUrl = signal<string | null>(null);
  readonly uploading = signal(false);
  readonly error = signal<string | null>(null);

  /** Storage key the current preview was loaded for. */
  private previewKey: string | null = null;

  constructor() {
    this.destroyRef.onDestroy(() => this.clearPreview());
  }

  ngOnChanges(): void {
    const media = asHeaderMedia(this.value);
    this.media.set(media);
    const key = media?.type === 'image' ? (media.file_key ?? null) : null;
    if (key === this.previewKey) return;
    this.clearPreview();
    if (!key) return;
    this.previewKey = key;
    this.api
      .getMediaBlob(key)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (blob) => {
          if (this.previewKey === key) this.previewUrl.set(URL.createObjectURL(blob));
        },
        // A missing preview is cosmetic — the file name still shows.
        error: () => undefined,
      });
  }

  iconFor(type: HeaderMedia['type']): string {
    return KIND_ICON[type];
  }

  onFile(input: HTMLInputElement): void {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    this.uploading.set(true);
    this.error.set(null);
    this.api
      .uploadMedia(file)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (res) => {
          this.uploading.set(false);
          this.valueChange.emit({
            type: res.type,
            file_key: res.file_key,
            filename: res.filename,
            mime_type: res.mime_type,
          });
        },
        error: (err) => {
          this.uploading.set(false);
          this.error.set(extractApiError(err) ?? 'Upload failed — try again.');
        },
      });
  }

  remove(): void {
    this.error.set(null);
    this.valueChange.emit(null);
  }

  private clearPreview(): void {
    const url = this.previewUrl();
    if (url) URL.revokeObjectURL(url);
    this.previewUrl.set(null);
    this.previewKey = null;
  }
}

function asHeaderMedia(raw: unknown): HeaderMedia | null {
  if (!raw || typeof raw !== 'object') return null;
  const m = raw as Record<string, unknown>;
  const type = m['type'];
  if (type !== 'image' && type !== 'video' && type !== 'document') return null;
  const fileKey = typeof m['file_key'] === 'string' ? m['file_key'] : '';
  const mediaId = typeof m['media_id'] === 'string' ? m['media_id'] : '';
  if (!fileKey && !mediaId) return null;
  return {
    type,
    ...(fileKey ? { file_key: fileKey } : { media_id: mediaId }),
    ...(typeof m['filename'] === 'string' ? { filename: m['filename'] } : {}),
    ...(typeof m['mime_type'] === 'string' ? { mime_type: m['mime_type'] } : {}),
  };
}
