'use client';

import * as CheckboxPrimitive from '@radix-ui/react-checkbox';
import { type ComponentPropsWithoutRef, type ElementRef, forwardRef, useId } from 'react';
import { Check } from '@/components/ui/icons';

interface CheckboxProps extends ComponentPropsWithoutRef<typeof CheckboxPrimitive.Root> {
  label?: string;
  description?: string;
}

const Checkbox = forwardRef<ElementRef<typeof CheckboxPrimitive.Root>, CheckboxProps>(
  ({ className = '', label, description, id: propId, ...props }, ref) => {
    const generatedId = useId();
    const id = propId ?? generatedId;

    const checkbox = (
      <CheckboxPrimitive.Root
        ref={ref}
        id={id}
        className={`peer size-6 shrink-0 bg-sc-bg-surface transition-colors duration-100 hover:bg-sc-fg-subtle disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:bg-fill-magenta data-[state=indeterminate]:bg-fill-magenta ${className}`}
        {...props}
      >
        <CheckboxPrimitive.Indicator className="flex items-center justify-center text-fill-ink">
          {props.checked === 'indeterminate' ? (
            <span className="h-1 w-3 bg-current" />
          ) : (
            <Check className="size-4.5 stroke-3" />
          )}
        </CheckboxPrimitive.Indicator>
      </CheckboxPrimitive.Root>
    );

    if (!label && !description) {
      return checkbox;
    }

    return (
      <div className="flex items-start gap-3">
        {checkbox}
        <div className="grid gap-0.5 leading-none">
          {label && (
            <label
              htmlFor={id}
              className="text-base font-medium text-sc-fg-primary cursor-pointer peer-disabled:cursor-not-allowed peer-disabled:opacity-50"
            >
              {label}
            </label>
          )}
          {description && <p className="text-sm text-sc-fg-muted">{description}</p>}
        </div>
      </div>
    );
  }
);
Checkbox.displayName = CheckboxPrimitive.Root.displayName;

export { Checkbox };
