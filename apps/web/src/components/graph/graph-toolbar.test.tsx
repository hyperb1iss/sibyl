import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@/test/utils';
import { GraphToolbar } from './graph-toolbar';

function toolbarProps() {
  return {
    zoomLevel: 'mixed' as const,
    onJumpToLevel: vi.fn(),
    onZoomIn: vi.fn(),
    onZoomOut: vi.fn(),
    isFullscreen: false,
    onToggleFullscreen: vi.fn(),
    searchTerm: '',
    onSearchChange: vi.fn(),
    onSearchSubmit: vi.fn(),
    areas: [
      { id: 'a', label: 'Orders', memberCount: 18 },
      { id: 'b', label: 'Billing', memberCount: 15 },
    ],
    selectedArea: null,
    onSelectArea: vi.fn(),
    kinds: [
      { type: 'task', count: 21 },
      { type: 'error_pattern', count: 12 },
    ],
    kindsBeside: false,
    selectedTypes: [] as string[],
    onTypesChange: vi.fn(),
    includeShared: true,
    onIncludeSharedChange: vi.fn(),
    sharedLabel: 'Shared',
    sharedAvailable: false,
    focusProjects: false,
    onFocusProjectsChange: vi.fn(),
    focusedProjectCount: 0,
    focusAvailable: false,
  };
}

describe('GraphToolbar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('forwards search and view controls', async () => {
    const props = toolbarProps();
    const { user } = render(<GraphToolbar {...props} />);

    await user.type(screen.getByLabelText('Find on the map'), 'sibyl{Enter}');
    await user.click(screen.getByRole('button', { name: 'Zoom in' }));
    await user.click(screen.getByRole('button', { name: 'Zoom out' }));
    await user.click(screen.getByRole('button', { name: 'whole map' }));

    expect(props.onSearchChange).toHaveBeenCalledTimes(5);
    expect(props.onSearchSubmit).toHaveBeenCalledOnce();
    expect(props.onZoomIn).toHaveBeenCalledOnce();
    expect(props.onZoomOut).toHaveBeenCalledOnce();
    expect(props.onJumpToLevel).toHaveBeenCalledWith('domains');
  });

  it('opens and folds every area from the menu', async () => {
    const props = toolbarProps();
    const view = render(<GraphToolbar {...props} />);

    await view.user.click(screen.getByRole('button', { name: 'more' }));
    await view.user.click(screen.getByRole('button', { name: 'open every area' }));
    expect(props.onJumpToLevel).toHaveBeenLastCalledWith('entities');

    view.rerender(<GraphToolbar {...props} zoomLevel="entities" />);
    await view.user.click(screen.getByRole('button', { name: 'open every area', pressed: true }));
    expect(props.onJumpToLevel).toHaveBeenLastCalledWith('domains');
  });

  it('goes to an area, and lets go of it', async () => {
    const props = toolbarProps();
    const view = render(<GraphToolbar {...props} />);

    await view.user.click(screen.getByRole('button', { name: 'more' }));
    await view.user.click(screen.getByRole('button', { name: /Orders/ }));
    expect(props.onSelectArea).toHaveBeenLastCalledWith('a');
    expect(screen.queryByRole('button', { name: /Billing/ })).not.toBeInTheDocument();

    view.rerender(<GraphToolbar {...props} selectedArea="a" />);
    await view.user.click(screen.getByRole('button', { name: 'more' }));
    await view.user.click(screen.getByRole('button', { name: /Orders/, pressed: true }));
    expect(props.onSelectArea).toHaveBeenLastCalledWith(null);
  });

  it('adds and clears kinds, by the name people use for them', async () => {
    const props = toolbarProps();
    const view = render(<GraphToolbar {...props} />);

    await view.user.click(screen.getByRole('button', { name: 'more' }));
    await view.user.click(screen.getByRole('button', { name: /gotcha/ }));
    expect(props.onTypesChange).toHaveBeenLastCalledWith(['error_pattern']);

    view.rerender(<GraphToolbar {...props} selectedTypes={['error_pattern']} />);
    await view.user.click(screen.getByRole('button', { name: /task/ }));
    expect(props.onTypesChange).toHaveBeenLastCalledWith(['error_pattern', 'task']);
    await view.user.click(screen.getByRole('button', { name: 'show everything' }));
    expect(props.onTypesChange).toHaveBeenLastCalledWith([]);
  });

  it('closes the menu on an outside pointer action and on Escape', async () => {
    const { user } = render(<GraphToolbar {...toolbarProps()} />);
    const trigger = screen.getByRole('button', { name: 'more' });

    await user.click(trigger);
    expect(screen.getByRole('button', { name: /task/ })).toBeInTheDocument();
    await user.click(document.body);
    expect(screen.queryByRole('button', { name: /task/ })).not.toBeInTheDocument();

    await user.click(trigger);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('button', { name: /task/ })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('switches the picked projects and the shared one off again', async () => {
    const props = {
      ...toolbarProps(),
      focusAvailable: true,
      focusProjects: true,
      focusedProjectCount: 2,
      sharedAvailable: true,
    };
    const { user } = render(<GraphToolbar {...props} />);

    await user.click(screen.getByRole('button', { name: /more/ }));
    await user.click(
      screen.getByRole('button', { name: 'only the 2 picked projects', pressed: true })
    );
    await user.click(screen.getByRole('button', { name: 'with Shared', pressed: true }));

    expect(props.onFocusProjectsChange).toHaveBeenCalledWith(false);
    expect(props.onIncludeSharedChange).toHaveBeenCalledWith(false);
  });
});
