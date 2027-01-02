'use client';

import { AnimatePresence, animate, motion, useMotionValue } from 'motion/react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { type ReactNode, type Ref, useCallback, useEffect, useRef } from 'react';
import { SibylLogo, SibylMark } from '@/components/brand/sibyl-logo';
import { SidebarCollapse, SidebarExpand, X } from '@/components/ui/icons';
import { Tooltip } from '@/components/ui/tooltip';
import { isInArea, NAVIGATION_AREAS } from '@/lib/constants/navigation';
import { isEditableTarget, isModifierChord } from '@/lib/keyboard';
import { useThemeShortcut } from '@/lib/theme';
import { useMobileNav } from './mobile-nav-context';
import { NavLink } from './nav-link';
import {
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_EXPANDED_WIDTH,
  useSidebarCollapsed,
} from './sidebar-collapse';
import { useNavCounts } from './use-nav-counts';
import { UserMenu } from './user-menu';

const ICON_BUTTON =
  'flex size-11 items-center justify-center text-sc-fg-muted -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface hover:text-sc-fg-primary';

function CollapseToggle({
  collapsed,
  onToggle,
  ref,
}: {
  collapsed: boolean;
  /** `byKey` when a key pressed the button, and not a pointer. */
  onToggle: (byKey: boolean) => void;
  ref: Ref<HTMLButtonElement>;
}) {
  const Icon = collapsed ? SidebarExpand : SidebarCollapse;
  const label = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
  return (
    <Tooltip content={`${label} (⌘B)`} side="right">
      <button
        ref={ref}
        type="button"
        // A click without a pointer comes from the keyboard.
        onClick={event => onToggle(event.detail === 0)}
        aria-label={label}
        aria-expanded={!collapsed}
        aria-controls="app-sidebar"
        className={ICON_BUTTON}
      >
        <Icon width={20} height={20} strokeWidth={1.9} />
      </button>
    </Tooltip>
  );
}

interface SidebarContentProps {
  collapsed?: boolean;
  onNavClick?: () => void;
  /** What stands at the end of the logo's row: fold on a desktop, close on a phone. */
  topAction?: ReactNode;
  /** What stands above the account when the rail is too narrow for a top action. */
  footAction?: ReactNode;
}

/**
 * Everything hangs on one line, 32px from the left: the logo's hexagon, the
 * icons and the avatar are centered on it, and names start at 56px. It is also
 * the middle of the folded rail, so nothing moves sideways when it folds.
 */
function SidebarContent({
  collapsed = false,
  onNavClick,
  topAction,
  footAction,
}: SidebarContentProps) {
  const pathname = usePathname();
  const counts = useNavCounts();

  return (
    <>
      <div className="flex h-23 shrink-0 items-start justify-between pt-6 pl-4.25">
        <Link href="/" onClick={onNavClick} aria-label="Sibyl home" className="block">
          {/* The mark is as tall as the hexagon inside the full logo. */}
          {collapsed ? <SibylMark className="h-[33.6px]" /> : <SibylLogo className="h-11" />}
        </Link>
        {topAction && <div className="-mt-1.25 mr-2.5">{topAction}</div>}
      </div>

      <nav aria-label="Main navigation" className="flex-1 overflow-y-auto overflow-x-hidden">
        {NAVIGATION_AREAS.map(area => (
          <NavLink
            key={area.id}
            href={area.href}
            icon={area.icon}
            count={counts[area.id]}
            isActive={isInArea(pathname, area)}
            collapsed={collapsed}
            onClick={onNavClick}
          >
            {area.name}
          </NavLink>
        ))}
      </nav>

      <div className="shrink-0">
        {footAction && <div className="flex justify-center">{footAction}</div>}
        <UserMenu collapsed={collapsed} onNavigate={onNavClick} />
      </div>
    </>
  );
}

export function Sidebar() {
  const { isOpen, close } = useMobileNav();
  const { collapsed, toggle, animate: animateWidth } = useSidebarCollapsed();
  const width = useMotionValue(SIDEBAR_EXPANDED_WIDTH);

  // Folding puts another button in the place of this one. Whoever is on it with
  // the keyboard stays on it, also when they fold with a shortcut.
  const foldButton = useRef<HTMLButtonElement>(null);
  const keepFocus = useRef(false);
  const fold = useCallback(
    (byKey: boolean) => {
      keepFocus.current = byKey && document.activeElement === foldButton.current;
      toggle();
    },
    [toggle]
  );
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs when the button changes places.
  useEffect(() => {
    if (keepFocus.current) foldButton.current?.focus();
    keepFocus.current = false;
  }, [collapsed]);
  const foldToggle = <CollapseToggle ref={foldButton} collapsed={collapsed} onToggle={fold} />;

  useThemeShortcut();

  // Drive the rail width through a motion value rather than the declarative
  // animate prop: state-driven re-animation of the prop did not fire under
  // the React Compiler build, while a value bound to style always does.
  useEffect(() => {
    const controls = animate(width, collapsed ? SIDEBAR_COLLAPSED_WIDTH : SIDEBAR_EXPANDED_WIDTH, {
      duration: animateWidth ? 0.2 : 0,
      ease: 'easeOut',
    });
    return () => controls.stop();
  }, [animateWidth, collapsed, width]);

  // Close mobile nav on route change
  useEffect(() => {
    close();
  }, [close]);

  // Close on escape key
  useEffect(() => {
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isOpen) {
        // This press closed the menu, and is not for the page behind it.
        e.preventDefault();
        close();
      }
    };
    document.addEventListener('keydown', handleEscape);
    return () => document.removeEventListener('keydown', handleEscape);
  }, [isOpen, close]);

  // Cmd/Ctrl+B anywhere, or a bare "[" outside text fields, flips the rail.
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isModifierChord(event) && !event.shiftKey && event.key.toLowerCase() === 'b') {
        event.preventDefault();
        fold(true);
        return;
      }
      if (
        event.key === '[' &&
        !event.metaKey &&
        !event.ctrlKey &&
        !event.altKey &&
        !isEditableTarget(event.target)
      ) {
        event.preventDefault();
        fold(true);
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [fold]);

  return (
    <>
      {/* Desktop Sidebar - hidden on mobile */}
      <motion.aside
        id="app-sidebar"
        data-sidebar-rail=""
        data-collapsed={collapsed ? '' : undefined}
        style={{ width }}
        className="hidden shrink-0 flex-col overflow-hidden bg-sc-bg-base md:flex"
      >
        <div data-sidebar-content="" className="flex min-h-0 flex-1 flex-col">
          <SidebarContent
            collapsed={collapsed}
            topAction={collapsed ? undefined : foldToggle}
            footAction={collapsed ? foldToggle : undefined}
          />
        </div>
      </motion.aside>

      {/* Mobile Drawer */}
      <AnimatePresence>
        {isOpen && (
          <>
            {/* Backdrop */}
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.2 }}
              className="fixed inset-0 z-40 bg-fill-ink/80 md:hidden"
              onClick={close}
              aria-hidden="true"
            />

            {/* Drawer */}
            <motion.aside
              initial={{ x: '-100%' }}
              animate={{ x: 0 }}
              exit={{ x: '-100%' }}
              transition={{ duration: 0.18, ease: 'easeOut' }}
              className="fixed inset-y-0 left-0 z-50 flex w-72 flex-col bg-sc-bg-base md:hidden"
            >
              <SidebarContent
                onNavClick={close}
                topAction={
                  <button
                    type="button"
                    onClick={close}
                    aria-label="Close navigation"
                    className={ICON_BUTTON}
                  >
                    <X width={20} height={20} strokeWidth={1.9} />
                  </button>
                }
              />
            </motion.aside>
          </>
        )}
      </AnimatePresence>
    </>
  );
}
