'use client';

import * as TooltipPrimitive from '@radix-ui/react-tooltip';
import {
  type ComponentPropsWithoutRef,
  type ElementRef,
  forwardRef,
  type ReactNode,
  useState,
} from 'react';
import { Flash, InfoCircle, LightBulb } from '@/components/ui/icons';

// Radix tooltip primitives
const TooltipProvider = TooltipPrimitive.Provider;
const TooltipRoot = TooltipPrimitive.Root;
const TooltipTrigger = TooltipPrimitive.Trigger;

const TooltipContent = forwardRef<
  ElementRef<typeof TooltipPrimitive.Content>,
  ComponentPropsWithoutRef<typeof TooltipPrimitive.Content>
>(({ className = '', sideOffset = 4, ...props }, ref) => (
  <TooltipPrimitive.Portal>
    <TooltipPrimitive.Content
      ref={ref}
      sideOffset={sideOffset}
      className={`z-50 overflow-hidden bg-fill-paper px-3 py-1.5 text-sm font-medium text-fill-ink ${className}`}
      {...props}
    />
  </TooltipPrimitive.Portal>
));
TooltipContent.displayName = TooltipPrimitive.Content.displayName;

// Simple Tooltip wrapper for common use cases
interface TooltipProps {
  content: ReactNode;
  children: ReactNode;
  side?: 'top' | 'bottom' | 'left' | 'right';
  delay?: number;
  /** Shows nothing. The child stays the same element, with its focus. */
  disabled?: boolean;
}

export function Tooltip({
  content,
  children,
  side = 'top',
  delay = 200,
  disabled = false,
}: TooltipProps) {
  const [open, setOpen] = useState(false);
  return (
    <TooltipProvider delayDuration={delay}>
      <TooltipRoot open={open && !disabled} onOpenChange={setOpen}>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
        <TooltipContent side={side}>{content}</TooltipContent>
      </TooltipRoot>
    </TooltipProvider>
  );
}

// Export primitives for advanced usage
export { TooltipContent, TooltipProvider, TooltipRoot, TooltipTrigger };

// Info/help tooltip component
interface InfoTooltipProps {
  content: ReactNode;
  size?: 'sm' | 'md';
}

export function InfoTooltip({ content, size = 'sm' }: InfoTooltipProps) {
  const sizeClasses = {
    sm: 'size-4.5 text-xs',
    md: 'size-5.5 text-sm',
  };

  return (
    <Tooltip content={content} side="top">
      <button
        type="button"
        className={`inline-flex cursor-help items-center justify-center rounded-full bg-sc-bg-surface font-semibold text-sc-fg-primary transition-colors duration-100 hover:bg-fill-cyan hover:text-fill-ink ${sizeClasses[size]}`}
        aria-label="More information"
      >
        ?
      </button>
    </Tooltip>
  );
}

// Contextual hint component - subtle guidance
interface HintProps {
  children: ReactNode;
  icon?: ReactNode;
  variant?: 'info' | 'tip' | 'warning';
  dismissible?: boolean;
  onDismiss?: () => void;
}

const HINT_VARIANTS = {
  info: { icon: <InfoCircle width={22} height={22} />, block: 'bg-fill-cyan text-fill-ink' },
  tip: { icon: <LightBulb width={22} height={22} />, block: 'bg-fill-violet text-fill-ink' },
  warning: { icon: <Flash width={22} height={22} />, block: 'bg-fill-yellow text-fill-ink' },
};

export function Hint({
  children,
  icon,
  variant = 'tip',
  dismissible = false,
  onDismiss,
}: HintProps) {
  const [visible, setVisible] = useState(true);
  const variantConfig = HINT_VARIANTS[variant];
  const displayIcon = icon ?? variantConfig.icon;

  if (!visible) return null;

  const handleDismiss = () => {
    setVisible(false);
    onDismiss?.();
  };

  return (
    <div className={`flex animate-slide-up items-start gap-3 p-4 ${variantConfig.block}`}>
      {displayIcon && <span className="shrink-0">{displayIcon}</span>}
      <div className="flex-1 text-base font-medium">{children}</div>
      {dismissible && (
        <button
          type="button"
          onClick={handleDismiss}
          className="shrink-0 hover:underline"
          aria-label="Dismiss"
        >
          ✕
        </button>
      )}
    </div>
  );
}
