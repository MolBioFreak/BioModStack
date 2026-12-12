import * as React from 'react';
import { cn } from './cn';

export interface SectionHeaderProps extends React.HTMLAttributes<HTMLDivElement> {
    title: string;
    description?: string;
    actions?: React.ReactNode;
}

export function SectionHeader({ title, description, actions, className, ...props }: SectionHeaderProps) {
    return (
        <div className={cn('flex flex-wrap items-center justify-between gap-3', className)} {...props}>
            <div>
                <h2 className='text-base font-semibold text-content-primary tracking-tight'>{title}</h2>
                {description && <p className='text-xs text-content-muted'>{description}</p>}
            </div>
            {actions && <div className='flex items-center gap-2'>{actions}</div>}
        </div>
    );
}
