import { fireEvent } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { EditableDate } from './editable-date';

const field = () => screen.getByLabelText('Due', { selector: 'input' }) as HTMLInputElement;

function open(onSave = vi.fn()) {
  render(<EditableDate value="2026-12-30" onSave={onSave} label="Due" />);
  fireEvent.click(screen.getByRole('button', { name: /^Due:/ }));
  return onSave;
}

/** The month, the day and four digits of a year each change the field on the way. */
function type() {
  fireEvent.keyDown(field(), { key: '0' });
  for (const value of ['2026-01-30', '2026-01-15', '0002-01-15', '0020-01-15', '2027-01-15'])
    fireEvent.change(field(), { target: { value } });
}

describe('EditableDate', () => {
  beforeEach(() => vi.useFakeTimers({ now: new Date(2026, 11, 23, 12), toFake: ['Date'] }));
  afterEach(() => vi.useRealTimers());

  it('waits for the whole date when one is typed', () => {
    const onSave = open();
    type();
    expect(onSave).not.toHaveBeenCalled();

    fireEvent.keyDown(field(), { key: 'Enter' });
    expect(onSave.mock.calls).toEqual([['2027-01-15']]);
  });

  it('saves a typed date when the picker closes', () => {
    const onSave = open();
    type();
    fireEvent.click(screen.getByText('in 7 days', { selector: 'button' }));
    expect(onSave.mock.calls).toEqual([['2027-01-15']]);
  });

  it('drops a typed date on Escape', () => {
    const onSave = open();
    type();
    fireEvent.keyDown(field(), { key: 'Escape' });
    expect(screen.queryByLabelText('Due', { selector: 'input' })).toBeNull();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('saves a day clicked in the calendar at once', () => {
    const onSave = open();
    fireEvent.pointerDown(field(), { pointerType: 'mouse' });
    fireEvent.change(field(), { target: { value: '2026-12-31' } });
    expect(onSave.mock.calls).toEqual([['2026-12-31']]);
  });
});
