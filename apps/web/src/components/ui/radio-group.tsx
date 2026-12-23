'use client';

import * as RadioGroupPrimitive from '@radix-ui/react-radio-group';
import { type ComponentPropsWithoutRef, type ElementRef, forwardRef } from 'react';

interface RadioGroupProps extends ComponentPropsWithoutRef<typeof RadioGroupPrimitive.Root> {
  orientation?: 'horizontal' | 'vertical';
}

const RadioGroup = forwardRef<ElementRef<typeof RadioGroupPrimitive.Root>, RadioGroupProps>(
  ({ className = '', orientation = 'vertical', ...props }, ref) => (
    <RadioGroupPrimitive.Root
      ref={ref}
      className={`
        grid gap-3
        ${orientation === 'horizontal' ? 'grid-flow-col auto-cols-max' : ''}
        ${className}
      `}
      {...props}
    />
  )
);
RadioGroup.displayName = RadioGroupPrimitive.Root.displayName;

interface RadioGroupItemProps extends ComponentPropsWithoutRef<typeof RadioGroupPrimitive.Item> {
  label?: string;
  description?: string;
}

const RadioGroupItem = forwardRef<ElementRef<typeof RadioGroupPrimitive.Item>, RadioGroupItemProps>(
  ({ className = '', label, description, ...props }, ref) => {
    const radio = (
      <RadioGroupPrimitive.Item
        ref={ref}
        className={`hex flex w-6 shrink-0 items-center justify-center bg-sc-bg-surface transition-colors duration-100 hover:bg-sc-fg-subtle disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:bg-fill-magenta ${className}`}
        {...props}
      >
        <RadioGroupPrimitive.Indicator className="flex items-center justify-center">
          <span className="hex block w-2.5 bg-fill-ink" />
        </RadioGroupPrimitive.Indicator>
      </RadioGroupPrimitive.Item>
    );

    if (!label && !description) {
      return radio;
    }

    return (
      // biome-ignore lint/a11y/noLabelWithoutControl: Radio input is inside the label
      <label className="flex items-start gap-3 cursor-pointer">
        {radio}
        <div className="grid gap-0.5 leading-none">
          {label && <span className="text-base font-medium text-sc-fg-primary">{label}</span>}
          {description && <p className="text-sm text-sc-fg-muted">{description}</p>}
        </div>
      </label>
    );
  }
);
RadioGroupItem.displayName = RadioGroupPrimitive.Item.displayName;

export { RadioGroup, RadioGroupItem };
