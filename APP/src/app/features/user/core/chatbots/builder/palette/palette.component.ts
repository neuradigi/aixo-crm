import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  HostListener,
  Output,
  computed,
  inject,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';

import { CanvasStateService } from '../canvas-state.service';
import { NodeTypeMeta, PaletteTab, nodesByTab } from '../node-type-registry';

/**
 * Left-rail palette (tasks/chatbot-builder Step 13 / mockup.html).
 *
 * Pabbly-style: two tabs (Messages / Actions) with grid tiles. On
 * click, the tile emits `(add)` with the node meta — the parent
 * (builder.page) picks the drop position and calls
 * `canvasState.addNode(meta, pos)`.
 */
@Component({
  selector: 'app-chatbot-palette',
  standalone: true,
  imports: [CommonModule, FormsModule, LucideAngularModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './palette.component.html',
})
export class ChatbotPaletteComponent {
  readonly canvas = inject(CanvasStateService);

  readonly tab = signal<PaletteTab>('messages');
  readonly search = signal<string>('');

  readonly filteredTiles = computed(() => {
    const t = this.tab();
    const term = this.search().trim().toLowerCase();
    let rows: NodeTypeMeta[] = nodesByTab(t);
    if (term) {
      rows = rows.filter((n) => n.label.toLowerCase().includes(term) || n.type.includes(term));
    }
    return rows;
  });

  @Output() add = new EventEmitter<NodeTypeMeta>();

  onTile(meta: NodeTypeMeta): void {
    // Drop the node at a safe canvas coord so click-to-add works
    // without a drag, THEN tell the parent — it scrolls to the new
    // node (now the selected one) and closes the drawer on phones.
    this.canvas.addNode(meta, this.nextDropPosition());
    this.add.emit(meta);
  }

  /** Active resize gesture, if any — the width-drag handle records
   *  the mouse start-X + current palette width, then the document
   *  mousemove listener updates the width until mouseup. */
  private resizeStart: { startX: number; startWidth: number } | null = null;

  onResizeMouseDown(evt: MouseEvent): void {
    if (evt.button !== 0) return;
    evt.preventDefault();
    this.resizeStart = {
      startX: evt.clientX,
      startWidth: this.canvas.paletteWidth(),
    };
  }

  @HostListener('document:pointermove', ['$event'])
  onDocumentMouseMove(evt: PointerEvent): void {
    if (!this.resizeStart) return;
    const dx = evt.clientX - this.resizeStart.startX;
    this.canvas.setPaletteWidth(this.resizeStart.startWidth + dx);
  }

  @HostListener('document:pointerup')
  @HostListener('document:pointercancel')
  onDocumentMouseUp(): void {
    this.resizeStart = null;
  }

  private nextDropPosition(): { x: number; y: number } {
    // Drop each new node 40px below the lowest card in the column so
    // the flow reads top-to-bottom. Uses the builder's measured card
    // heights (button / ask cards run 350–500px); 260px is the guess
    // for a card that hasn't rendered yet.
    const existing = this.canvas.nodes();
    if (!existing.length) return { x: 0, y: 0 };
    const heights = this.canvas.cardHeights();
    const bottom = Math.max(...existing.map((n) => n.position.y + (heights[n.id] ?? 260)));
    return { x: 0, y: bottom + 40 };
  }
}
