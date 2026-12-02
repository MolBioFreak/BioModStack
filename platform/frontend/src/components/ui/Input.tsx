import * as React from 'react';
import { BMS_CONTROL } from './bmsStyle';
import { cn } from './cn';

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
    ({ className, ...props }, ref) => (
        <input
            ref={ref}
            className={cn(
                BMS_CONTROL,
                'h-9 w-full px-3 py-1.5 text-sm text-content-primary placeholder:text-content-muted',
                'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent',
                'disabled:cursor-not-allowed disabled:opacity-50',
                className,
            )}
            {...props}
        />
    ),
);
Input.displayName = 'Input';

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(
    ({ className, ...props }, ref) => (
        <textarea
            ref={ref}
            className={cn(
                BMS_CONTROL,
                'min-h-[72px] w-full px-3 py-2 text-sm text-content-primary placeholder:text-content-muted',
                'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent',
                'disabled:cursor-not-allowed disabled:opacity-50',
                className,
            )}
            {...props}
        />
    ),
);
Textarea.displayName = 'Textarea';

export function Label({ className, ...props }: React.LabelHTMLAttributes<HTMLLabelElement>) {
    return <label className={cn('text-xs font-medium text-content-secondary', className)} {...props} />;
}

export function FieldHint({ className, ...props }: React.HTMLAttributes<HTMLParagraphElement>) {
    return <p className={cn('text-xs text-content-muted', className)} {...props} />;
}

export function FieldError({ className, ...props }: React.HTMLAttributes<HTMLParagraphElement>) {
    return <p role='alert' className={cn('text-xs text-error', className)} {...props} />;
}
