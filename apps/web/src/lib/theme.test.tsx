import { act, Suspense, use } from 'react';
import { hydrateRoot } from 'react-dom/client';
import { renderToString } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ThemeProvider, useTheme } from './theme';

function ThemeName() {
  const { preference, theme } = useTheme();
  return (
    <span>
      {preference}/{theme}
    </span>
  );
}

function Wait({ on }: { on: Promise<void> }) {
  use(on);
  return <ThemeName />;
}

describe('theme', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    document.body.innerHTML = '';
    document.documentElement.removeAttribute('data-theme');
  });

  it('hydrates a late Suspense boundary from the server markup, then shows the saved theme', async () => {
    const ready = Object.assign(Promise.resolve(), { status: 'fulfilled', value: undefined });
    const tree = (on: Promise<void>) => (
      <ThemeProvider>
        <Suspense fallback={null}>
          <Wait on={on} />
        </Suspense>
      </ThemeProvider>
    );

    const container = document.createElement('div');
    document.body.append(container);
    container.innerHTML = renderToString(tree(ready));
    expect(container.textContent).toBe('system/neon');

    localStorage.setItem('sibyl-theme', 'dawn');
    const onRecoverableError = vi.fn();
    const { promise: later, resolve: release } = Promise.withResolvers<void>();

    // The provider hydrates and commits first; the boundary follows.
    await act(async () => {
      hydrateRoot(container, tree(later), { onRecoverableError });
    });
    await act(async () => release());

    expect(onRecoverableError).not.toHaveBeenCalled();
    expect(container.textContent).toBe('dawn/dawn');
    expect(document.documentElement).toHaveAttribute('data-theme', 'dawn');
  });
});
