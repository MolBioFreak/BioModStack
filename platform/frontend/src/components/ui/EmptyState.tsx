import * as React from 'react';
import { cn } from './cn';

export interface EmptyStateProps extends React.HTMLAttributes<HTMLDivElement> {
    title: string;
    description?: string;
    icon?: React.ReactNode;
    action?: React.ReactNode;
}

export function EmptyState({ title, description, icon, action, className, ...props }: EmptyStateProps) {
    return (
        <div
            className={cn(
                'flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border-secondary bg-surface-secondary/40 px-6 py-8 text-center',
                className,
            )}
            {...props}
        >
            {icon && <div className='text-content-muted'>{icon}</div>}
            <h4 className='text-sm font-medium text-content-primary'>{title}</h4>
            {description && <p className='max-w-md text-xs text-content-muted'>{description}</p>}
            {action && <div className='mt-2'>{action}</div>}
        </div>
    );
}
