import { useCallback, useRef, useState, type MutableRefObject } from 'react';

import type { AlignmentSession } from '../../../lib/ngsAlignmentSession';
import {
    parseLocalIgvRange,
    resolveBoundSessionLocus,
    type AlignmentReadLocus,
    type PendingSessionNavigation,
} from '../../../lib/ngsAlignmentViewer';
import type { OwnedIgvNavigation } from './types';

interface UseIgvNavigationParams {
    selectedAlignmentSession: AlignmentSession | null;
    igvModalOpen: boolean;
    openIgvModal: () => void;
    igvCurrentLocus: AlignmentReadLocus | null;
    igvBrowserRef: MutableRefObject<UntypedApiValue | null>;
    igvLoadTokenRef: MutableRefObject<number>;
    selectedAlignmentSessionIdRef: MutableRefObject<string>;
    setIgvError: (message: string | null) => void;
}

export function useIgvNavigation({
    selectedAlignmentSession,
    igvModalOpen,
    openIgvModal,
    igvCurrentLocus,
    igvBrowserRef,
    igvLoadTokenRef,
    selectedAlignmentSessionIdRef,
    setIgvError,
}: UseIgvNavigationParams) {
    const [igvRangeInput, setIgvRangeInput] = useState('');
    const [igvRangeError, setIgvRangeError] = useState<string | null>(null);
    const pendingIgvLocusRef = useRef<PendingSessionNavigation | null>(null);
    const igvNavigationRequestIdRef = useRef(0);
    const igvNavigationOwnerRef = useRef<OwnedIgvNavigation | null>(null);

    const searchOwnedIgvNavigation = useCallback(async (
        browser: UntypedApiValue,
        loadToken: number,
        initialOwner: OwnedIgvNavigation,
    ) => {
        let owner = initialOwner;
        while (true) {
            await Promise.resolve(browser.search(owner.navigation.locus));
            if (
                igvLoadTokenRef.current !== loadToken
                || igvBrowserRef.current !== browser
                || selectedAlignmentSessionIdRef.current !== owner.navigation.sessionId
            ) return;
            const currentOwner = igvNavigationOwnerRef.current;
            if (!currentOwner || currentOwner.navigation.sessionId !== owner.navigation.sessionId) return;
            if (currentOwner === owner) {
                if (pendingIgvLocusRef.current === owner.navigation) pendingIgvLocusRef.current = null;
                return;
            }
            owner = currentOwner;
        }
    }, [igvBrowserRef, igvLoadTokenRef, selectedAlignmentSessionIdRef]);

    const navigateToVerifiedLocus = useCallback((position_1based: number, end_1based: number | undefined, source: string, targetContig?: string) => {
        if (!selectedAlignmentSession?.ready || !selectedAlignmentSession.reference.contig) {
            setIgvError(`Cannot navigate ${source}: the selected alignment session has no authoritative reference contig.`);
            return;
        }
        const contig = targetContig || selectedAlignmentSession.reference.contig;
        const locus = resolveBoundSessionLocus(
            selectedAlignmentSession.session_id,
            selectedAlignmentSession.session_id,
            contig,
            position_1based,
            end_1based ?? position_1based,
        );
        if (!locus) {
            setIgvError(`Cannot navigate ${source}: invalid or unbound locus.`);
            return;
        }
        const navigation: PendingSessionNavigation = { sessionId: selectedAlignmentSession.session_id, locus };
        const owner: OwnedIgvNavigation = { requestId: igvNavigationRequestIdRef.current + 1, navigation };
        igvNavigationRequestIdRef.current = owner.requestId;
        igvNavigationOwnerRef.current = owner;
        pendingIgvLocusRef.current = navigation;
        const browser = igvBrowserRef.current;
        if (igvModalOpen && browser && typeof browser.search === 'function') {
            const loadToken = igvLoadTokenRef.current;
            void searchOwnedIgvNavigation(browser, loadToken, owner).catch((error: unknown) => {
                if (
                    igvNavigationOwnerRef.current !== owner
                    || igvLoadTokenRef.current !== loadToken
                    || igvBrowserRef.current !== browser
                    || selectedAlignmentSessionIdRef.current !== navigation.sessionId
                ) return;
                setIgvError(`Failed to navigate selected IGV session: ${error instanceof Error ? error.message : String(error)}`);
            });
            return;
        }
        void openIgvModal();
    }, [igvBrowserRef, igvLoadTokenRef, igvModalOpen, openIgvModal, searchOwnedIgvNavigation, selectedAlignmentSession, selectedAlignmentSessionIdRef, setIgvError]);

    const navigateFromSignalWorkbench = useCallback((contig: string, start_1based: number, end_1based: number, source: string) => {
        const reference = selectedAlignmentSession?.reference;
        const allowed = reference && (
            contig === reference.contig
            || Boolean(reference.contigs?.some((entry) => entry.contig === contig))
        );
        if (!allowed) {
            setIgvError(`Cannot navigate ${source}: locus contig is not bound to the selected alignment session.`);
            return;
        }
        navigateToVerifiedLocus(start_1based, end_1based, source, contig);
    }, [navigateToVerifiedLocus, selectedAlignmentSession?.reference, setIgvError]);

    const navigateToLocalIgvRange = useCallback((value: string, source: string) => {
        const reference = selectedAlignmentSession?.reference;
        const referenceContig = reference?.contig;
        const referenceLength = reference?.length_bp;
        if (!referenceContig || typeof referenceLength !== 'number') {
            setIgvRangeError(`Cannot navigate ${source}: authoritative reference bounds are unavailable.`);
            return;
        }
        const locus = parseLocalIgvRange(value, referenceContig, referenceLength, reference.contigs);
        if (!locus) {
            setIgvRangeError(`Range must use ${referenceContig}:start-end within 1-${referenceLength}.`);
            return;
        }
        const coordinates = /^([^:\s]+):([0-9]+)-([0-9]+)$/.exec(locus);
        if (!coordinates) {
            setIgvRangeError('Range is malformed.');
            return;
        }
        setIgvRangeInput(locus);
        setIgvRangeError(null);
        navigateToVerifiedLocus(Number(coordinates[2]), Number(coordinates[3]), source, coordinates[1]);
    }, [navigateToVerifiedLocus, selectedAlignmentSession]);

    const focusReadableIgvRange = useCallback(() => {
        const reference = selectedAlignmentSession?.reference;
        if (!reference) {
            setIgvRangeError('Cannot focus reference bases: authoritative reference bounds are unavailable.');
            return;
        }
        const activeContigEntry = (igvCurrentLocus && reference.contigs?.find((entry) => entry.contig === igvCurrentLocus.contig))
            || { contig: reference.contig, length_bp: reference.length_bp };
        const currentStart = igvCurrentLocus?.contig === activeContigEntry.contig ? igvCurrentLocus.start : 1;
        const currentEnd = igvCurrentLocus?.contig === activeContigEntry.contig ? igvCurrentLocus.end : Math.min(activeContigEntry.length_bp, 100);
        const center = Math.floor((currentStart + currentEnd) / 2);
        let start = Math.max(1, center - 49);
        const end = Math.min(activeContigEntry.length_bp, start + 99);
        start = Math.max(1, end - 99);
        navigateToLocalIgvRange(`${activeContigEntry.contig}:${start}-${end}`, 'Read bases');
    }, [igvCurrentLocus, navigateToLocalIgvRange, selectedAlignmentSession]);

    return {
        igvRangeInput, setIgvRangeInput, igvRangeError, setIgvRangeError,
        pendingIgvLocusRef, igvNavigationOwnerRef,
        searchOwnedIgvNavigation, navigateToVerifiedLocus, navigateFromSignalWorkbench,
        navigateToLocalIgvRange, focusReadableIgvRange,
    };
}
