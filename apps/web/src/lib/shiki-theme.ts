/** Code colors, taken from the page's own text colors so both themes can read them. */
export const silkCircuitTheme = {
  name: 'silk-circuit',
  type: 'dark' as const,
  colors: {
    'editor.background': 'var(--sc-bg-dark)',
    'editor.foreground': 'var(--sc-fg-primary)',
  },
  tokenColors: [
    {
      scope: ['comment', 'punctuation.definition.comment'],
      settings: { foreground: 'var(--sc-fg-muted)', fontStyle: 'italic' },
    },
    { scope: ['string', 'string.quoted'], settings: { foreground: 'var(--sc-green)' } },
    {
      scope: [
        'constant.numeric',
        'constant.language',
        'constant.other',
        'entity.name.tag',
        'keyword.operator',
      ],
      settings: { foreground: 'var(--sc-coral)' },
    },
    {
      scope: ['keyword', 'storage.type', 'storage.modifier'],
      settings: { foreground: 'var(--sc-purple)' },
    },
    {
      scope: [
        'entity.name.function',
        'support.function',
        'support.type.property-name',
        'meta.object-literal.key',
      ],
      settings: { foreground: 'var(--sc-cyan)' },
    },
    {
      scope: ['entity.name.class', 'entity.name.type', 'support.class'],
      settings: { foreground: 'var(--sc-yellow)' },
    },
    { scope: ['variable', 'variable.other'], settings: { foreground: 'var(--sc-fg-primary)' } },
    { scope: ['variable.parameter'], settings: { foreground: 'var(--sc-orange)' } },
    { scope: ['entity.other.attribute-name'], settings: { foreground: 'var(--sc-green)' } },
    { scope: ['punctuation', 'meta.brace'], settings: { foreground: 'var(--sc-fg-muted)' } },
  ],
};
