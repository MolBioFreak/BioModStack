import { useEffect, useRef } from 'react';
import type React from 'react';

export interface DragScrollRailProps extends React.HTMLAttributes<HTMLDivElement> {
    children: React.ReactNode;
    contentClassName: string;
}

function useHorizontalDragScroll() {
    const viewportRef = useRef<HTMLDivElement | null>(null);
    const dragStateRef = useRef({
        pointerId: null as number | null,
        startX: 0,
        scrollLeft: 0,
        moved: false,
    });
    const suppressClickUntilRef = useRef(0);
    const cleanupRef = useRef<(() => void) | null>(null);

    useEffect(() => {
        return () => {
            cleanupRef.current?.();
            cleanupRef.current = null;
        };
    }, []);

    const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0) {
            return;
        }

        const target = event.target as HTMLElement | null;
        if (target?.closest('[data-bms-drag-scroll-ignore="true"]')) {
            return;
        }

        const viewport = viewportRef.current;
        if (!viewport || viewport.scrollWidth <= viewport.clientWidth + 4) {
            return;
        }

        cleanupRef.current?.();

        dragStateRef.current = {
            pointerId: event.pointerId,
            startX: event.clientX,
            scrollLeft: viewport.scrollLeft,
            moved: false,
        };

        const handlePointerMove = (moveEvent: PointerEvent) => {
            const state = dragStateRef.current;
            if (state.pointerId !== moveEvent.pointerId) {
                return;
            }

            const deltaX = moveEvent.clientX - state.startX;
            if (!state.moved && Math.abs(deltaX) > 6) {
                state.moved = true;
            }
            if (!state.moved) {
                return;
            }

            suppressClickUntilRef.current = Date.now() + 100;
            viewport.scrollLeft = state.scrollLeft - deltaX;
            moveEvent.preventDefault();
        };

        const cleanup = () => {
            window.removeEventListener('pointermove', handlePointerMove);
            window.removeEventListener('pointerup', handlePointerEnd);
            window.removeEventListener('pointercancel', handlePointerEnd);
            cleanupRef.current = null;
            dragStateRef.current = {
                pointerId: null,
                startX: 0,
                scrollLeft: 0,
                moved: false,
            };
        };

        const handlePointerEnd = (endEvent: PointerEvent) => {
            const state = dragStateRef.current;
            if (state.pointerId !== endEvent.pointerId) {
                return;
            }
            if (state.moved) {
                suppressClickUntilRef.current = Date.now() + 100;
            }
            cleanup();
        };

        cleanupRef.current = cleanup;
        window.addEventListener('pointermove', handlePointerMove);
        window.addEventListener('pointerup', handlePointerEnd);
        window.addEventListener('pointercancel', handlePointerEnd);
    };

    const handleClickCapture = (event: React.MouseEvent<HTMLDivElement>) => {
        if (Date.now() < suppressClickUntilRef.current) {
            event.preventDefault();
            event.stopPropagation();
        }
    };

    return {
        viewportRef,
        handlePointerDown,
        handleClickCapture,
    };
}

export function DragScrollRail({
    children,
    className,
    contentClassName,
    style,
    ...props
}: DragScrollRailProps) {
    const { viewportRef, handlePointerDown, handleClickCapture } = useHorizontalDragScroll();

    return (
        <div
            {...props}
            ref={viewportRef}
            onPointerDown={handlePointerDown}
            onClickCapture={handleClickCapture}
            className={className}
            style={{ touchAction: 'pan-x', ...style }}
        >
            <div className={contentClassName}>
                {children}
            </div>
        </div>
    );
}
