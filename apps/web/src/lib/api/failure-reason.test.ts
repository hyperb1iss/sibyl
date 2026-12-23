import { describe, expect, it } from 'vitest';
import { failureReason } from '@/lib/api/failure-reason';

describe('failureReason', () => {
  it('takes the message out of an API error', () => {
    const body = { error: 'internal_error', message: 'Failed to read it', request_id: 'req_1' };
    expect(failureReason(new Error(JSON.stringify(body)))).toBe('Failed to read it.');
  });

  it('never shows raw JSON or HTML', () => {
    expect(failureReason(new Error('{"detail":[1]}'))).toBe('Something went wrong.');
    expect(failureReason(new Error('<html>'))).toBe('Something went wrong.');
    expect(failureReason(undefined)).toBe('Something went wrong.');
  });

  it('keeps a plain message as it is', () => {
    expect(failureReason(new Error('Is that a real address?'))).toBe('Is that a real address?');
  });

  it("uses the caller's words when the server gave none", () => {
    expect(failureReason(new Error('{}'), "That didn't save.")).toBe("That didn't save.");
  });
});
