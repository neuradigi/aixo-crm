import { ComponentFixture, TestBed } from '@angular/core/testing';

import { MobileSelectComponent, MobileSelectOption } from './mobile-select.component';

/**
 * update-status-refresh Step 3 — an option's optional `description`
 * renders as a muted second line, always as plain text, and search keeps
 * matching the label only.
 */
describe('MobileSelectComponent', () => {
  let fixture: ComponentFixture<MobileSelectComponent>;

  function open(options: MobileSelectOption[], searchable = false): void {
    TestBed.configureTestingModule({ imports: [MobileSelectComponent] });
    fixture = TestBed.createComponent(MobileSelectComponent);
    fixture.componentRef.setInput('options', options);
    fixture.componentRef.setInput('searchable', searchable);
    fixture.detectChanges();
    (fixture.nativeElement.querySelector('button') as HTMLButtonElement).click();
    fixture.detectChanges();
  }

  function optionButtons(): HTMLButtonElement[] {
    return Array.from(document.querySelectorAll<HTMLButtonElement>('[role="option"]'));
  }

  afterEach(() => fixture.destroy());

  it('shows the description as a muted line under the label', () => {
    open([
      { value: 'a', label: 'Following up', description: 'Marketing · en · Hi there' },
      { value: 'b', label: 'Plain' },
    ]);
    const [rich, plain] = optionButtons();
    const hint = rich.querySelector('.text-faint') as HTMLElement;
    expect(rich.textContent).toContain('Following up');
    expect(hint.textContent?.trim()).toBe('Marketing · en · Hi there');
    expect(plain.querySelector('.text-faint')).toBeNull();
  });

  it('renders markup in a description as text, never as HTML', () => {
    const markup = '<img src="x" onerror="window.__pwned = true">';
    open([{ value: 'a', label: 'Template', description: markup }]);
    const [option] = optionButtons();
    expect(option.querySelector('img')).toBeNull();
    expect(option.textContent).toContain(markup);
  });

  it('searches the label, not the description', () => {
    open(
      [
        { value: 'a', label: 'Welcome', description: 'Marketing · en · Diwali offer' },
        { value: 'b', label: 'Diwali sale' },
      ],
      true,
    );
    (
      fixture.componentInstance as unknown as { searchQuery: { set(v: string): void } }
    ).searchQuery.set('diwali');
    fixture.detectChanges();
    expect(optionButtons().map((b) => b.textContent?.trim())).toEqual(['Diwali sale']);
  });
});
