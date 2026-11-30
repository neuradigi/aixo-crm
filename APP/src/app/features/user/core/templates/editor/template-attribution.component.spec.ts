import { TestBed } from '@angular/core/testing';

import type { StaffListItem } from '../../staff/staff-api.service';
import type { TemplateRead } from '../templates-api.service';
import { TemplateAttributionComponent } from './template-attribution.component';

describe('TemplateAttributionComponent', () => {
  const CREATOR = 'u-creator';
  const EDITOR = 'u-editor';
  const staff = new Map<string, StaffListItem>([
    [CREATOR, { id: CREATOR, full_name: 'Asha Rao' } as StaffListItem],
    [EDITOR, { id: EDITOR, full_name: 'Vikram Shah' } as StaffListItem],
  ]);

  function render(overrides: Partial<TemplateRead>): string {
    TestBed.configureTestingModule({ imports: [TemplateAttributionComponent] });
    const fixture = TestBed.createComponent(TemplateAttributionComponent);
    fixture.componentRef.setInput('template', {
      current_version: 1,
      created_by_user_id: CREATOR,
      updated_by_user_id: CREATOR,
      created_at: '2026-11-01T09:00:00Z',
      updated_at: '2026-11-20T09:00:00Z',
      last_reviewed_by_user_id: null,
      last_reviewed_action: null,
      last_reviewed_at: null,
      ...overrides,
    } as TemplateRead);
    fixture.componentRef.setInput('staffById', staff);
    fixture.detectChanges();
    return (fixture.nativeElement as HTMLElement).textContent?.replace(/\s+/g, ' ') ?? '';
  }

  it('shows the current version', () => {
    expect(render({ current_version: 3 })).toContain('Version v3');
  });

  it('shows the update date when the creator made the last edit', () => {
    const text = render({});
    expect(text).toContain('Updated · Nov 20, 2026');
    expect(text).not.toContain('Updated by');
  });

  it('names the editor when someone else made the last edit', () => {
    expect(render({ updated_by_user_id: EDITOR })).toContain('Updated by Vikram Shah');
  });

  it('shows the latest approval', () => {
    const text = render({
      last_reviewed_by_user_id: EDITOR,
      last_reviewed_action: 'publish',
      last_reviewed_at: '2026-11-21T09:00:00Z',
    });
    expect(text).toContain('Approved by Vikram Shah');
  });
});
