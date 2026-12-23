const AGENTS: Record<string, string> = {
  claude: 'Claude Code',
  'claude-code': 'Claude Code',
  codex: 'Codex',
  cursor: 'Cursor',
  opencode: 'OpenCode',
};

/** What to call an agent whose client labels it "claude-code" or "agent:codex". */
export function agentName(label: string): string {
  const name = label.replace(/^agent:/, '');
  return AGENTS[name.toLowerCase()] ?? name;
}
