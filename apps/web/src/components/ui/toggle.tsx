import { getEntityColorVar, getEntityFill } from '@/lib/constants/entities';

interface ToggleProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  size?: 'sm' | 'md';
  label?: string;
  description?: string;
}

const sizes: Record<
  NonNullable<ToggleProps['size']>,
  { track: string; thumb: string; translate: string }
> = {
  sm: { track: 'h-5 w-9', thumb: 'size-4', translate: 'translate-x-4' },
  md: { track: 'h-6 w-11', thumb: 'size-5', translate: 'translate-x-5' },
};

export function Toggle({
  checked,
  onChange,
  disabled = false,
  size = 'md',
  label,
  description,
}: ToggleProps) {
  const sizeStyles = sizes[size];

  return (
    <div className="flex items-center gap-3">
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={`relative inline-flex shrink-0 transition-colors duration-100 ${sizeStyles.track} ${checked ? 'bg-fill-magenta' : 'bg-sc-bg-surface'} ${disabled ? 'cursor-not-allowed opacity-50' : ''}`}
      >
        <span
          className={`absolute top-0.5 left-0.5 transition-transform duration-100 ${sizeStyles.thumb} ${checked ? `bg-fill-ink ${sizeStyles.translate}` : 'bg-sc-fg-primary'}`}
        />
      </button>
      {(label || description) && (
        <div>
          {label && (
            <span
              className={`text-base font-medium ${disabled ? 'text-sc-fg-subtle' : 'text-sc-fg-primary'}`}
            >
              {label}
            </span>
          )}
          {description && <p className="text-sm text-sc-fg-muted">{description}</p>}
        </div>
      )}
    </div>
  );
}

const CHIP =
  'inline-flex min-h-9 items-center gap-2 px-3 text-sm font-semibold transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50';
const CHIP_OFF = 'bg-sc-bg-highlight text-sc-fg-secondary hover:bg-sc-bg-surface';
const CHIP_ON = 'bg-fill-magenta text-fill-ink';

interface ChipProps {
  active: boolean;
  onClick: () => void;
  disabled?: boolean;
}

/** A filter that is on or off. */
export function FilterChip({
  active,
  onClick,
  children,
  disabled,
}: ChipProps & { children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={active}
      className={`${CHIP} lowercase ${active ? CHIP_ON : CHIP_OFF}`}
    >
      {children}
    </button>
  );
}

export function TagChip({ tag, active, onClick, disabled }: ChipProps & { tag: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={active}
      className={`${CHIP} ${active ? CHIP_ON : CHIP_OFF}`}
    >
      {tag}
    </button>
  );
}

/** Filter by kind of memory. The kind's own color fills the chip when it is on. */
export function EntityTypeChip({
  entityType,
  active,
  onClick,
  count,
  disabled,
}: ChipProps & { entityType: string; count?: number }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={active}
      className={`${CHIP} lowercase ${active ? getEntityFill(entityType) : CHIP_OFF}`}
    >
      <span
        aria-hidden="true"
        className="hex w-3.5"
        style={{ backgroundColor: active ? 'currentColor' : getEntityColorVar(entityType) }}
      />
      {entityType.replace(/_/g, ' ')}
      {count !== undefined && count > 0 && <span className="font-medium">{count}</span>}
    </button>
  );
}
