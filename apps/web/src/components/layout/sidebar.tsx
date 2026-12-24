'use client';

import { AnimatePresence, animate, motion, useMotionValue } from 'motion/react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useEffect } from 'react';
import { SibylLogo, SibylMark } from '@/components/brand/sibyl-logo';
import { NavArrowLeft, X } from '@/components/ui/icons';
import { ThemeToggleCompact } from '@/components/ui/theme-toggle';
import { Tooltip } from '@/components/ui/tooltip';
import { isInArea, NAVIGATION_AREAS, SETTINGS_AREA } from '@/lib/constants/navigation';
import { isEditableTarget, isModifierChord } from '@/lib/keyboard';
import { useMobileNav } from './mobile-nav-context';
import { NavLink } from './nav-link';
import {
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_EXPANDED_WIDTH,
  useSidebarCollapsed,
} from './sidebar-collapse';
import { useNavCounts } from './use-nav-counts';
import { UserMenu } from './user-menu';

interface SidebarContentProps {
  collapsed?: boolean;
  onNavClick?: () => void;
  onToggleCollapse?: () => void;
}

function SidebarContent({ collapsed = false, onNavClick, onToggleCollapse }: SidebarContentProps) {
  const pathname = usePathname();
  const counts = useNavCounts();

  return (
    <>
      <div className={`flex h-23 shrink-0 items-center ${collapsed ? 'justify-center' : 'px-5.5'}`}>
        <Link href="/" onClick={onNavClick} aria-label="Sibyl home" className="block">
          {collapsed ? <SibylMark className="h-9" /> : <SibylLogo className="h-11" />}
        </Link>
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

      <div className="shrink-0 pb-3">
        <div className={`flex pb-1 ${collapsed ? 'flex-col items-center' : 'px-3'}`}>
          <ThemeToggleCompact />
          {onToggleCollapse && (
            <Tooltip
              content={collapsed ? 'Expand sidebar (⌘B)' : 'Collapse sidebar (⌘B)'}
              side="right"
            >
              <button
                type="button"
                onClick={onToggleCollapse}
                aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                aria-expanded={!collapsed}
                aria-controls="app-sidebar"
                className="flex size-11 items-center justify-center text-sc-fg-muted transition-colors duration-100 hover:bg-sc-bg-surface hover:text-sc-fg-primary"
              >
                <NavArrowLeft
                  width={20}
                  height={20}
                  className={`transition-transform duration-200 ${collapsed ? 'rotate-180' : ''}`}
                />
              </button>
            </Tooltip>
          )}
        </div>
        <NavLink
          href={SETTINGS_AREA.href}
          icon={SETTINGS_AREA.icon}
          isActive={isInArea(pathname, SETTINGS_AREA)}
          collapsed={collapsed}
          preserveProjectsContext={false}
          onClick={onNavClick}
        >
          {SETTINGS_AREA.name}
        </NavLink>
        <UserMenu collapsed={collapsed} onNavigate={onNavClick} />
      </div>
    </>
  );
}

export function Sidebar() {
  const { isOpen, close } = useMobileNav();
  const { collapsed, toggle, animate: animateWidth } = useSidebarCollapsed();
  const width = useMotionValue(SIDEBAR_EXPANDED_WIDTH);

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
        toggle();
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
        toggle();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [toggle]);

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
          <SidebarContent collapsed={collapsed} onToggleCollapse={toggle} />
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
              {/* Close button */}
              <button
                type="button"
                onClick={close}
                className="absolute top-6 right-3 flex size-11 items-center justify-center text-sc-fg-muted transition-colors duration-100 hover:bg-sc-bg-surface hover:text-sc-fg-primary"
                aria-label="Close navigation"
              >
                <X width={20} height={20} />
              </button>

              <SidebarContent onNavClick={close} />
            </motion.aside>
          </>
        )}
      </AnimatePresence>
    </>
  );
}
