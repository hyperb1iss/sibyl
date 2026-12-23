'use client';

import * as TabsPrimitive from '@radix-ui/react-tabs';
import { type ComponentPropsWithoutRef, type ElementRef, forwardRef } from 'react';

// Tabs root
interface TabsProps extends ComponentPropsWithoutRef<typeof TabsPrimitive.Root> {
  variant?: 'underline' | 'pills' | 'enclosed';
}

const Tabs = forwardRef<ElementRef<typeof TabsPrimitive.Root>, TabsProps>(
  ({ className = '', variant = 'underline', ...props }, ref) => (
    <TabsPrimitive.Root ref={ref} data-variant={variant} className={`${className}`} {...props} />
  )
);
Tabs.displayName = TabsPrimitive.Root.displayName;

// Tabs list container
interface TabsListProps extends ComponentPropsWithoutRef<typeof TabsPrimitive.List> {
  fullWidth?: boolean;
}

const TabsList = forwardRef<ElementRef<typeof TabsPrimitive.List>, TabsListProps>(
  ({ className = '', fullWidth = false, ...props }, ref) => (
    <TabsPrimitive.List
      ref={ref}
      className={`inline-flex items-stretch gap-1 [div[data-variant=underline]_&]:gap-6 ${fullWidth ? 'w-full' : ''} ${className}`}
      {...props}
    />
  )
);
TabsList.displayName = TabsPrimitive.List.displayName;

// Individual tab trigger
const TabsTrigger = forwardRef<
  ElementRef<typeof TabsPrimitive.Trigger>,
  ComponentPropsWithoutRef<typeof TabsPrimitive.Trigger>
>(({ className = '', ...props }, ref) => (
  <TabsPrimitive.Trigger
    ref={ref}
    className={`
      inline-flex min-h-11 items-center justify-center gap-2
      text-base font-semibold font-wide text-sc-fg-muted
      transition-colors duration-100
      hover:text-sc-fg-primary
      disabled:pointer-events-none disabled:opacity-50

      /* Underline: a thick rule under the open tab */
      [div[data-variant=underline]_&]:border-b-4
      [div[data-variant=underline]_&]:border-transparent
      [div[data-variant=underline]_&]:data-[state=active]:border-fill-magenta
      [div[data-variant=underline]_&]:data-[state=active]:text-sc-fg-primary

      /* Pills and enclosed: solid blocks */
      [div[data-variant=pills]_&]:bg-sc-bg-highlight [div[data-variant=enclosed]_&]:bg-sc-bg-highlight
      [div[data-variant=pills]_&]:px-4 [div[data-variant=enclosed]_&]:px-4
      [div[data-variant=pills]_&]:data-[state=active]:bg-fill-magenta
      [div[data-variant=pills]_&]:data-[state=active]:text-fill-ink
      [div[data-variant=enclosed]_&]:data-[state=active]:bg-sc-bg-elevated
      [div[data-variant=enclosed]_&]:data-[state=active]:text-sc-fg-primary

      ${className}
    `}
    {...props}
  />
));
TabsTrigger.displayName = TabsPrimitive.Trigger.displayName;

// Tab content panel
const TabsContent = forwardRef<
  ElementRef<typeof TabsPrimitive.Content>,
  ComponentPropsWithoutRef<typeof TabsPrimitive.Content>
>(({ className = '', ...props }, ref) => (
  <TabsPrimitive.Content
    ref={ref}
    className={`mt-4 [div[data-variant=enclosed]_&]:mt-0 [div[data-variant=enclosed]_&]:bg-sc-bg-elevated [div[data-variant=enclosed]_&]:p-4 ${className}`}
    {...props}
  />
));
TabsContent.displayName = TabsPrimitive.Content.displayName;

export { Tabs, TabsContent, TabsList, TabsTrigger };
