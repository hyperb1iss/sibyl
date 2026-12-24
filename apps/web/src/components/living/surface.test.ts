import { describe, expect, it } from 'vitest';
import { CATALOG } from './catalog';
import { CATALOG_ID, readMessages, readSurface } from './surface';

const page = (components: unknown[]) => [
  { version: '1.0', createSurface: { surfaceId: 'page', catalogId: CATALOG_ID } },
  { version: '1.0', updateComponents: { surfaceId: 'page', components } },
];
const problems = (components: unknown[]) => readSurface(page(components), CATALOG).problems;

describe('readMessages', () => {
  it('leaves ordinary documents alone', () => {
    expect(readMessages('# A plan')).toBeNull();
    expect(readMessages('[link](https://example.com)')).toBeNull();
    expect(readMessages('[{"rows": 3}]')).toBeNull();
  });
});

describe('readSurface', () => {
  it('accepts a page built from the catalog', () => {
    expect(
      problems([
        { id: 'root', component: 'Stack', children: ['open'] },
        { id: 'open', component: 'Tasks', title: 'open', project: 'Orders', status: ['doing'] },
      ])
    ).toEqual([]);
  });

  it.each([
    ['a component we do not have', { component: 'Html', html: '<b>' }, 'no component called Html'],
    ['a name every object has', { component: 'constructor' }, 'no component called constructor'],
    [
      'a property we do not take',
      { component: 'Note', text: 'hi', onClick: 'x' },
      'onClick is not',
    ],
    ['a value of the wrong kind', { component: 'Tasks', title: 'x', limit: 900 }, 'limit must be'],
    ['a missing property', { component: 'Tasks' }, 'title is missing'],
  ])('names %s', (_case, part, message) => {
    const found = problems([
      { id: 'root', component: 'Stack', children: ['part'] },
      { id: 'part', ...part },
    ]);
    expect(found.join(' ')).toContain(message);
  });

  it('refuses a loop, which would draw for ever', () => {
    const loop = problems([
      { id: 'root', component: 'Stack', children: ['inner'] },
      { id: 'inner', component: 'Stack', children: ['root'] },
    ]);
    expect(loop).toEqual(['root is placed more than once.']);
    const apart = problems([
      { id: 'root', component: 'Note', text: 'hi' },
      { id: 'a', component: 'Stack', children: ['b'] },
      { id: 'b', component: 'Stack', children: ['a'] },
    ]);
    expect(apart).toEqual(['a is not on the page.', 'b is not on the page.']);
  });
});
