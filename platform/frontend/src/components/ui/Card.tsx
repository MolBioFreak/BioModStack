import * as React from 'react';
import { BMS_PANEL_SURFACE, BMS_PANEL_SURFACE_SOFT } from './bmsStyle';
import { cn } from './cn';

export interface CardProps extends React.HTMLAttributes<HTMLDivElement> {
    soft?: boolean;
}

export const Card = React.forwardRef<HTMLDivElement, CardProps>(
    ({ className, soft = false, ...props }, ref) => (
        <div
            ref={ref}
            className={cn(soft ? BMS_PANEL_SURFACE_SOFT : BMS_PANEL_SURFACE, className)}
            {...props}
        />
    ),
);
Card.displayName = 'Card';

export function CardHeader({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
    return <div className={cn('flex items-start justify-between gap-3 px-4 py-3 border-b border-border-primary/70', className)} {...props} />;
}

export function CardTitle({ className, ...props }: React.HTMLAttributes<HTMLHeadingElement>) {
    return <h3 className={cn('text-sm font-semibold text-content-primary tracking-tight', className)} {...props} />;
}

export function CardDescription({ className, ...props }: React.HTMLAttributes<HTMLParagraphElement>) {
    return <p className={cn('text-xs text-content-muted', className)} {...props} />;
}

export function CardContent({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
    return <div className={cn('p-4', className)} {...props} />;
}

export function CardFooter({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
    return <div className={cn('flex items-center justify-end gap-2 px-4 py-3 border-t border-border-primary/70', className)} {...props} />;
}
