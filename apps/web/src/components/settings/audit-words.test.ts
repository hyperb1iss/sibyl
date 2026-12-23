import { describe, expect, it } from 'vitest';
import { actionWords, needsLook } from './audit-words';

describe('actionWords', () => {
  it('says a known action the way a person would', () => {
    expect(actionWords('auth.api_key.create')).toBe('created an API key');
  });

  it('spells out an action it has never seen', () => {
    expect(actionWords('memory.new_thing')).toBe('ran memory new thing');
  });
});

describe('needsLook', () => {
  it.each(['memory.policy_deny', 'memory.task_learning.manage_denied', 'auth.login_failed'])(
    'flags %s',
    action => expect(needsLook(action)).toBe(true)
  );

  it('leaves ordinary actions alone', () => {
    expect(needsLook('org.switch')).toBe(false);
  });
});
