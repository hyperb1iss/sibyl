import {
  forwardRef,
  type InputHTMLAttributes,
  type ReactNode,
  type TextareaHTMLAttributes,
} from 'react';

// The underline is the field's state: nothing at rest, cyan while typing, red on error.
const FIELD =
  'w-full border-b-3 bg-sc-bg-highlight text-sc-fg-primary transition-colors duration-100 focus:border-sc-cyan focus:outline-none disabled:cursor-not-allowed disabled:opacity-50';

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  icon?: ReactNode;
  error?: string;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(
  ({ icon, error, className = '', ...props }, ref) => {
    return (
      <div className="relative">
        {icon && (
          <span className="absolute left-3 top-1/2 -translate-y-1/2 text-sc-fg-muted pointer-events-none">
            {icon}
          </span>
        )}
        <input
          ref={ref}
          className={`${FIELD} min-h-11 pr-4 ${icon ? 'pl-11' : 'pl-4'} ${error ? 'border-sc-red' : 'border-transparent'} ${className}`}
          {...props}
        />
        {error && <p className="mt-1.5 text-sm text-sc-red">{error}</p>}
      </div>
    );
  }
);

Input.displayName = 'Input';

// Search-specific input with larger styling
interface SearchInputProps extends InputProps {
  onSubmit?: () => void;
}

export const SearchInput = forwardRef<HTMLInputElement, SearchInputProps>(
  ({ onSubmit, className = '', ...props }, ref) => {
    return (
      <div className="relative">
        <span className="absolute left-4 top-1/2 -translate-y-1/2 text-sc-fg-muted text-lg pointer-events-none">
          ⌕
        </span>
        <input
          ref={ref}
          type="text"
          className={`${FIELD} min-h-13 border-transparent pl-12 pr-4 text-lg ${className}`}
          onKeyDown={e => {
            if (e.key === 'Enter' && onSubmit) onSubmit();
          }}
          {...props}
        />
      </div>
    );
  }
);

SearchInput.displayName = 'SearchInput';

// Textarea component
interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  error?: string;
  monospace?: boolean;
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(
  ({ error, monospace = false, className = '', ...props }, ref) => {
    return (
      <div>
        <textarea
          ref={ref}
          className={`${FIELD} resize-none px-4 py-3 ${monospace ? 'font-mono text-sm' : ''} ${error ? 'border-sc-red' : 'border-transparent'} ${className}`}
          {...props}
        />
        {error && <p className="mt-1.5 text-sm text-sc-red">{error}</p>}
      </div>
    );
  }
);

Textarea.displayName = 'Textarea';

// Label component
interface LabelProps {
  htmlFor?: string;
  children: ReactNode;
  description?: string;
  required?: boolean;
}

export function Label({ htmlFor, children, description, required }: LabelProps) {
  return (
    <div className="mb-2">
      <label htmlFor={htmlFor} className="block text-base font-semibold text-sc-fg-primary">
        {children}
        {required && <span className="text-sc-red ml-1">*</span>}
      </label>
      {description && <p className="mt-0.5 text-sm text-sc-fg-muted">{description}</p>}
    </div>
  );
}
