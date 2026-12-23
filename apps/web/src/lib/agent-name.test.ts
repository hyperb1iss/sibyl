import { describe, expect, it } from 'vitest';
import { agentName } from './agent-name';

describe('agentName', () => {
  it('uses the names their makers use', () => {
    expect(agentName('claude-code')).toBe('Claude Code');
    expect(agentName('agent:codex')).toBe('Codex');
    expect(agentName('Cursor')).toBe('Cursor');
  });

  it('leaves the name someone gave their own agent alone', () => {
    expect(agentName('night-shift')).toBe('night-shift');
  });
});
