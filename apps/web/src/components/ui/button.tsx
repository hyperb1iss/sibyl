import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { Spinner } from './spinner';

type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'outline' | 'link';
type ButtonSize = 'sm' | 'md' | 'lg';

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  icon?: ReactNode;
  children: ReactNode;
}

const BASE =
  'inline-flex items-center justify-center font-semibold font-wide transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50';

const variants: Record<ButtonVariant, string> = {
  primary: 'bg-fill-magenta text-fill-ink hover:bg-fill-magenta-bright',
  secondary: 'bg-sc-bg-highlight text-sc-fg-primary hover:bg-sc-bg-surface',
  ghost: 'bg-transparent text-sc-fg-muted hover:bg-sc-bg-highlight hover:text-sc-fg-primary',
  danger: 'bg-sc-bg-highlight text-sc-red hover:bg-fill-red hover:text-fill-ink',
  outline:
    'border-2 border-sc-bg-surface bg-transparent text-sc-fg-primary hover:border-sc-fg-primary',
  link: 'bg-transparent text-sc-cyan underline underline-offset-4 hover:text-sc-fg-primary',
};

const sizes: Record<ButtonSize, string> = {
  sm: 'min-h-9 px-3.5 text-sm gap-1.5',
  md: 'min-h-11 px-4.5 text-base gap-2',
  lg: 'min-h-13 px-6 text-lg gap-2.5',
};

function ButtonContent({
  loading,
  size,
  icon,
  children,
}: Pick<ButtonProps, 'loading' | 'icon' | 'children'> & { size: ButtonSize }) {
  if (loading) {
    return (
      <>
        <Spinner size={size === 'lg' ? 'md' : 'sm'} color="current" />
        <span>{children}</span>
      </>
    );
  }
  return (
    <>
      {icon && <span className="shrink-0">{icon}</span>}
      {children}
    </>
  );
}

export function Button({
  variant = 'primary',
  size = 'md',
  loading = false,
  icon,
  type = 'button',
  disabled,
  children,
  className = '',
  ...props
}: ButtonProps) {
  return (
    <button
      type={type}
      disabled={disabled || loading}
      className={`${BASE} ${variants[variant]} ${variant === 'link' ? 'gap-1' : sizes[size]} ${className}`}
      {...props}
    >
      <ButtonContent loading={loading} size={size} icon={icon}>
        {children}
      </ButtonContent>
    </button>
  );
}

/** A solid block of one color, for an action that belongs to a colored thing. */
interface ColorButtonProps extends Omit<ButtonProps, 'variant'> {
  color: 'purple' | 'cyan' | 'coral' | 'yellow' | 'green' | 'red';
}

const colorStyles: Record<ColorButtonProps['color'], string> = {
  purple: 'bg-fill-magenta text-fill-ink hover:bg-fill-paper',
  cyan: 'bg-fill-cyan text-fill-ink hover:bg-fill-paper',
  coral: 'bg-fill-coral text-fill-ink hover:bg-fill-paper',
  yellow: 'bg-fill-yellow text-fill-ink hover:bg-fill-paper',
  green: 'bg-fill-green text-fill-ink hover:bg-fill-paper',
  red: 'bg-fill-red text-fill-ink hover:bg-fill-paper',
};

export function ColorButton({
  color,
  size = 'md',
  loading = false,
  icon,
  type = 'button',
  disabled,
  children,
  className = '',
  ...props
}: ColorButtonProps) {
  return (
    <button
      type={type}
      disabled={disabled || loading}
      className={`${BASE} ${colorStyles[color]} ${sizes[size]} ${className}`}
      {...props}
    >
      <ButtonContent loading={loading} size={size} icon={icon}>
        {children}
      </ButtonContent>
    </button>
  );
}

// Icon button for compact actions
interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> {
  icon: ReactNode;
  label: string; // For accessibility
  size?: ButtonSize;
  variant?: 'default' | 'ghost';
}

const iconSizes: Record<ButtonSize, string> = {
  sm: 'size-8 text-sm',
  md: 'size-11 text-base',
  lg: 'size-13 text-lg',
};

export function IconButton({
  icon,
  label,
  size = 'md',
  variant = 'default',
  type = 'button',
  className = '',
  ...props
}: IconButtonProps) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center text-sc-fg-muted transition-colors duration-100 hover:bg-sc-bg-surface hover:text-sc-fg-primary disabled:cursor-not-allowed disabled:opacity-50 ${iconSizes[size]} ${variant === 'default' ? 'bg-sc-bg-highlight' : 'bg-transparent'} ${className}`}
      aria-label={label}
      {...props}
    >
      {icon}
    </button>
  );
}
