'use client';

import * as SwitchPrimitive from '@radix-ui/react-switch';
import { type ComponentPropsWithoutRef, type ElementRef, forwardRef, useId } from 'react';

interface SwitchProps extends ComponentPropsWithoutRef<typeof SwitchPrimitive.Root> {
  label?: string;
  description?: string;
  size?: 'sm' | 'md' | 'lg';
}

const sizes = {
  sm: { track: 'h-5 w-9', thumb: 'size-4 data-[state=checked]:translate-x-4' },
  md: { track: 'h-6 w-11', thumb: 'size-5 data-[state=checked]:translate-x-5' },
  lg: { track: 'h-7 w-13', thumb: 'size-6 data-[state=checked]:translate-x-6' },
};

const Switch = forwardRef<ElementRef<typeof SwitchPrimitive.Root>, SwitchProps>(
  ({ className = '', label, description, size = 'md', id: propId, ...props }, ref) => {
    const generatedId = useId();
    const id = propId ?? generatedId;
    const sizeConfig = sizes[size];

    const switchElement = (
      <SwitchPrimitive.Root
        ref={ref}
        id={id}
        className={`peer inline-flex shrink-0 cursor-pointer items-center border-2 border-transparent transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:bg-fill-magenta data-[state=unchecked]:bg-sc-bg-surface ${sizeConfig.track} ${className}`}
        {...props}
      >
        <SwitchPrimitive.Thumb
          className={`pointer-events-none block bg-sc-fg-primary transition-transform duration-100 data-[state=checked]:bg-fill-ink ${sizeConfig.thumb}`}
        />
      </SwitchPrimitive.Root>
    );

    if (!label && !description) {
      return switchElement;
    }

    return (
      <div className="flex items-center gap-3">
        {switchElement}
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
Switch.displayName = SwitchPrimitive.Root.displayName;

export { Switch };
