import * as React from 'react';
import { cn } from './cn';

export type ButtonVariant = 'primary' | 'secondary' | 'outline' | 'ghost' | 'danger';
export type ButtonSize = 'xs' | 'sm' | 'md' | 'lg' | 'icon';

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
    variant?: ButtonVariant;
    size?: ButtonSize;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
    primary: 'bg-accent text-white border border-accent hover:brightness-110 shadow-sm',
    secondary: 'bg-surface-tertiary text-content-primary border border-border-secondary hover:bg-card-hover',
    outline: 'bg-transparent text-content-primary border border-border-primary hover:bg-surface-tertiary/70',
    ghost: 'bg-transparent text-content-secondary border border-transparent hover:bg-surface-tertiary/60 hover:text-content-primary',
    danger: 'bg-error/15 text-error border border-error/40 hover:bg-error/25',
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
    xs: 'h-7 px-2 text-xs gap-1 rounded',
    sm: 'h-8 px-2.5 text-xs gap-1.5 rounded-md',
    md: 'h-9 px-3.5 text-sm gap-2 rounded-lg',
    lg: 'h-10 px-4 text-sm gap-2 rounded-lg',
    icon: 'h-8 w-8 p-0 rounded-md',
};

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
    ({ className, variant = 'secondary', size = 'md', type = 'button', ...props }, ref) => (
        <button
            ref={ref}
            type={type}
            className={cn(
                'inline-flex items-center justify-center font-medium transition-colors select-none',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent',
                'disabled:pointer-events-none disabled:opacity-50',
                VARIANT_CLASSES[variant],
                SIZE_CLASSES[size],
                className,
            )}
            {...props}
        />
    ),
);
Button.displayName = 'Button';
