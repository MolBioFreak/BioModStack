import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useInputOwnership } from '../useInputOwnership';
import type { Primer } from '../../types';
import {
    calculatePrimerQc,
    calculatePrimerTm,
    createPrimer,
    deletePrimer as deletePrimerApi,
    fetchPrimers,
    togglePrimerFavorite,
    type Primer as LibraryPrimer,
    type PrimerCreate,
    type PrimerQcResponse,
    type PrimerTmResult,
} from '../../../../lib/api';
import {
    cleanNucleotideSequence,
    inferSequenceTypeFromSequence,
    isValidNucleotideSequence,
    resolvePrimerBindings,
    sequenceUnitLabel,
} from '../../utils/nucleotides';
import {
    createSelectionSnapshot,
    getPrimerHighlightRegions,
    prepareSelectionPrimer,
} from '../../utils/selectionActions';
import {
    buildLibrarySequencePrimer,
    buildManualOrPinnedPrimer,
    type PrimerPanelProps,
    type PrimerPanelTab,
    type SelectionPrimerDraft,
} from './primerHelpers';
import { usePrimerDesignAndQc } from './usePrimerDesignAndQc';

export function usePrimerController({
    sequenceData,
    selection,
    onHighlight,
    onAddPrimer,
    onAddPrimers,
    tmOptions,
    tmSettings,
}: Omit<PrimerPanelProps, 'onRemovePrimer' | 'onTmSettingsChange'>) {
    const [newPrimerName, setNewPrimerName] = useState('');
    const [newPrimerSeq, setNewPrimerSeq] = useState('');
    const [isReverse, setIsReverse] = useState(false);
    const [selectionPrimerDraft, setSelectionPrimerDraft] = useState<SelectionPrimerDraft | null>(null);
    const [hoveredPrimerId, setHoveredPrimerId] = useState<string | null>(null);
    const [activeTab, setActiveTab] = useState<PrimerPanelTab>('sequence');

    const [libraryPrimers, setLibraryPrimers] = useState<LibraryPrimer[]>([]);
    const [libraryLoading, setLibraryLoading] = useState(false);
    const [libraryHasMore, setLibraryHasMore] = useState(false);
    const libraryOffset = useRef(0);
    const [librarySearch, setLibrarySearch] = useState('');
    const [showFavoritesOnly, setShowFavoritesOnly] = useState(false);
    const [saveToLibrary, setSaveToLibrary] = useState(true);
    const [addingPrimer, setAddingPrimer] = useState(false);
    const addingPrimerRef = useRef(false);
    const [error, setError] = useState<string | null>(null);
    const [draftTmState, setDraftTmState] = useState<{ token: object; value: PrimerTmResult | null } | null>(null);
    const [draftTmLoading, setDraftTmLoading] = useState(false);
    const [draftQc, setDraftQc] = useState<PrimerQcResponse['primers'][number]['qc'] | null>(null);

    const sequenceType: 'dna' | 'rna' = sequenceData.sequenceType === 'rna' ? 'rna' : 'dna';
    const unitLabel = sequenceUnitLabel(sequenceType);

    useEffect(() => {
        setSelectionPrimerDraft(null);
    }, [sequenceData.sequence, sequenceData.circular, sequenceType]);

    const selectedRegion = useMemo(() => {
        const snapshot = createSelectionSnapshot(selection, sequenceData.sequence, sequenceData.circular);
        return snapshot ? { ...snapshot, start: snapshot.placement.start, end: snapshot.placement.end } : null;
    }, [selection, sequenceData.circular, sequenceData.sequence]);

    const designAndQc = usePrimerDesignAndQc({
        sequenceData,
        sequenceType,
        activeTab,
        selectedRegion,
        tmOptions,
        tmSettings,
        onAddPrimer,
        onAddPrimers,
        setError,
    });

    const cleanedDraftPrimer = useMemo(() => cleanNucleotideSequence(newPrimerSeq), [newPrimerSeq]);
    const draftBindings = useMemo(() => resolvePrimerBindings(sequenceData.sequence, cleanedDraftPrimer, {
        reverse: isReverse,
        sequenceType,
        circular: sequenceData.circular,
    }), [cleanedDraftPrimer, isReverse, sequenceData.circular, sequenceData.sequence, sequenceType]);
    const draftBinding = draftBindings[0] ?? null;
    const draftTmSequence = useMemo(() => {
        if (!cleanedDraftPrimer) return '';
        if (!draftBinding) return cleanedDraftPrimer;
        return cleanedDraftPrimer.slice(cleanedDraftPrimer.length - draftBinding.annealLength);
    }, [cleanedDraftPrimer, draftBinding]);

    const tmOwner = useInputOwnership([draftTmSequence, tmSettings]);
    const draftTmResult = draftTmState?.token === tmOwner.token ? draftTmState.value : null;
    const addOwner = useInputOwnership([sequenceData.sequence, sequenceData.circular, sequenceData.name, sequenceType, newPrimerSeq, newPrimerName, isReverse, selectionPrimerDraft, tmSettings]);
    const libraryOwner = useInputOwnership([activeTab, librarySearch, showFavoritesOnly]);
    const libraryOwnerRef = useRef(libraryOwner);
    libraryOwnerRef.current = libraryOwner;
    const tmOwnerRef = useRef(tmOwner);
    tmOwnerRef.current = tmOwner;

    const libraryRequest = useRef(0);
    const loadLibrary = useCallback(async (append = false) => {
        const request = ++libraryRequest.current;
        const activeOwner = libraryOwnerRef.current;
        setLibraryLoading(true);
        setError(null);
        try {
            const response = await fetchPrimers({
                search: librarySearch || undefined,
                favorites_only: showFavoritesOnly,
                limit: 50,
                offset: append ? libraryOffset.current : 0,
            });
            if (activeOwner.isCurrent() && request === libraryRequest.current) {
                libraryOffset.current = (append ? libraryOffset.current : 0) + response.data.length;
                setLibraryPrimers(current => append ? [...current, ...response.data] : response.data);
                setLibraryHasMore(response.data.length === 50);
            }
        } catch (loadError) {
            if (activeOwner.isCurrent() && request === libraryRequest.current) {
                if (!append) setLibraryPrimers([]);
                setError(loadError instanceof Error ? loadError.message : 'Primer library lookup failed');
            }
        } finally {
            if (activeOwner.isCurrent() && request === libraryRequest.current) setLibraryLoading(false);
        }
    }, [librarySearch, showFavoritesOnly]);
    const currentLoadLibrary = useRef(loadLibrary);
    currentLoadLibrary.current = loadLibrary;

    useEffect(() => {
        setLibraryPrimers([]);
        setLibraryHasMore(false);
        libraryOffset.current = 0;
        if (activeTab !== 'library') return;
        setLibraryLoading(true);
        setError(null);
        const timer = window.setTimeout(() => void loadLibrary(), 250);
        return () => window.clearTimeout(timer);
    }, [activeTab, loadLibrary]);

    const calculateTmForSequence = useCallback(async (
        sequence: string,
        explicitSequenceType?: 'dna' | 'rna',
        signal?: AbortSignal,
    ): Promise<PrimerTmResult | null> => {
        const cleaned = cleanNucleotideSequence(sequence);
        if (!cleaned) return null;
        try {
            const response = await calculatePrimerTm({
                primers: [{ sequence: cleaned, sequence_type: explicitSequenceType || inferSequenceTypeFromSequence(cleaned) }],
                settings: tmSettings,
            }, signal);
            return response.data[0] ?? null;
        } catch (tmError) {
            if (!signal?.aborted) console.error('Failed to calculate primer Tm:', tmError);
            return null;
        }
    }, [tmSettings]);

    useEffect(() => {
        const activeTmOwner = tmOwnerRef.current;
        setDraftTmState({ token: activeTmOwner.token, value: null });
        setDraftTmLoading(false);
        if (activeTab !== 'sequence' || !cleanedDraftPrimer || !isValidNucleotideSequence(cleanedDraftPrimer)) return;
        let cancelled = false;
        const controller = new AbortController();
        setDraftTmLoading(true);
        const timer = window.setTimeout(async () => {
            const value = await calculateTmForSequence(draftTmSequence, inferSequenceTypeFromSequence(draftTmSequence), controller.signal);
            if (!cancelled && activeTmOwner.isCurrent()) {
                setDraftTmState({ token: activeTmOwner.token, value });
                setDraftTmLoading(false);
            }
        }, 250);
        return () => { cancelled = true; controller.abort(); window.clearTimeout(timer); };
    }, [activeTab, calculateTmForSequence, cleanedDraftPrimer, draftTmSequence]);

    useEffect(() => {
        setDraftQc(null);
        if (!designAndQc.qcRequestProfile || activeTab !== 'sequence' || !cleanedDraftPrimer || !isValidNucleotideSequence(cleanedDraftPrimer)) return;
        let cancelled = false;
        const controller = new AbortController();
        const timer = window.setTimeout(async () => {
            const response = await calculatePrimerQc({
                profile: designAndQc.qcRequestProfile!,
                primers: [{ sequence: cleanedDraftPrimer, sequence_type: inferSequenceTypeFromSequence(cleanedDraftPrimer) }],
                template_sequence: sequenceData.sequence,
                template_sequence_type: sequenceType,
                template_is_circular: sequenceData.circular,
                include_pairwise: false,
            }, controller.signal).catch(() => null);
            if (!cancelled) setDraftQc(response?.data.primers[0]?.qc || null);
        }, 250);
        return () => { cancelled = true; controller.abort(); window.clearTimeout(timer); };
    }, [activeTab, cleanedDraftPrimer, designAndQc.qcRequestProfile, sequenceData.circular, sequenceData.sequence, sequenceType]);

    const handleSelectionAsPrimer = (reverse: boolean) => {
        if (!selectedRegion) return;
        setError(null);
        const direction = reverse ? 'reverse' : 'forward';
        const prepared = prepareSelectionPrimer(selectedRegion, direction, sequenceType);
        setNewPrimerSeq(prepared.sequence);
        setIsReverse(reverse);
        setSelectionPrimerDraft({
            snapshot: selectedRegion,
            direction,
            expectedSequence: prepared.sequence,
            templateSequence: sequenceData.sequence,
            templateCircular: sequenceData.circular,
            templateType: sequenceType,
        });
        setNewPrimerName(`Primer_${reverse ? 'Rev' : 'Fwd'}_${selectedRegion.start + 1}`);
    };

    const addPrimer = async () => {
        if (addingPrimerRef.current) return;
        const cleanedPrimer = cleanNucleotideSequence(newPrimerSeq);
        if (!cleanedPrimer || cleanedPrimer.length < 10) return;
        if (!isValidNucleotideSequence(newPrimerSeq)) { setError('Primer contains invalid nucleotide characters.'); return; }
        addingPrimerRef.current = true;
        setAddingPrimer(true);
        setError(null);
        try {
            const pinnedPrepared = selectionPrimerDraft
                ? prepareSelectionPrimer(selectionPrimerDraft.snapshot, selectionPrimerDraft.direction, sequenceType)
                : null;
            const usePinnedPlacement = Boolean(
                selectionPrimerDraft && pinnedPrepared
                && selectionPrimerDraft.templateSequence === sequenceData.sequence
                && selectionPrimerDraft.templateCircular === sequenceData.circular
                && selectionPrimerDraft.templateType === sequenceType
                && cleanedPrimer === cleanNucleotideSequence(selectionPrimerDraft.expectedSequence)
                && isReverse === (selectionPrimerDraft.direction === 'reverse'),
            );
            const binding = usePinnedPlacement && selectionPrimerDraft
                ? { start: selectionPrimerDraft.snapshot.placement.start, end: selectionPrimerDraft.snapshot.placement.end, annealLength: selectionPrimerDraft.snapshot.length }
                : draftBinding;
            if (!binding) {
                setError('No primer annealing site was found on the current construct. Tailed primers are supported, but the 3′ annealing region must match.');
                return;
            }
            const sequenceTypeForPrimer = inferSequenceTypeFromSequence(cleanedPrimer);
            const annealSequence = cleanedPrimer.slice(cleanedPrimer.length - binding.annealLength);
            const effectiveTmResult = (annealSequence === draftTmSequence ? draftTmResult : null) ?? await calculateTmForSequence(
                annealSequence,
                inferSequenceTypeFromSequence(annealSequence),
            );
            if (!addOwner.isCurrent()) return;
            const primerName = newPrimerName || `Primer_${(sequenceData.primers?.length || 0) + 1}`;
            const primer = buildManualOrPinnedPrimer({
                primerName, cleanedPrimer, sequenceTypeForPrimer, binding, isReverse, usePinnedPlacement,
                selectionPrimerDraft, pinnedPrepared, effectiveTmResult, annealSequence, tmSettings,
                sequenceLength: sequenceData.sequence.length, circular: sequenceData.circular,
            });
            if (saveToLibrary) {
                try {
                    const libraryData: PrimerCreate = {
                        name: primer.name,
                        sequence: primer.sequence,
                        sequence_type: sequenceTypeForPrimer,
                        primer_type: isReverse ? 'reverse' : 'forward',
                        binding_strand: primer.strand,
                        tm_settings: tmSettings,
                    };
                    await createPrimer(libraryData);
                } catch (createError) {
                    if (addOwner.isCurrent()) setError(`Primer was not added: library save failed. ${createError instanceof Error ? createError.message : 'Retry, or uncheck Save to library.'}`);
                    return;
                }
            }
            if (!addOwner.isCurrent()) return;
            onAddPrimer(primer);
            setNewPrimerName('');
            setNewPrimerSeq('');
            setIsReverse(false);
            setSelectionPrimerDraft(null);
            setDraftTmState({ token: tmOwner.token, value: null });
        } finally {
            addingPrimerRef.current = false;
            setAddingPrimer(false);
        }
    };

    const highlightPrimer = (primer: Primer | null) => {
        const primersToHighlight = primer ? [primer] : (sequenceData.primers || []);
        onHighlight(primersToHighlight.flatMap((existingPrimer) => (
            getPrimerHighlightRegions(existingPrimer, existingPrimer.strand === 1 ? '#22c55e' : '#ef4444', existingPrimer.name, sequenceData.sequence.length, sequenceData.circular)
        )));
    };

    const addLibraryPrimerToSequence = async (libPrimer: LibraryPrimer) => {
        const bindings = resolvePrimerBindings(sequenceData.sequence, libPrimer.sequence, {
            reverse: libPrimer.binding_strand === -1,
            sequenceType,
            circular: sequenceData.circular,
        });
        const binding = bindings[0];
        if (!binding) { setError(`Primer "${libPrimer.name}" does not anneal to the current construct.`); return; }
        setError(null);
        const annealSequence = libPrimer.sequence.slice(libPrimer.sequence.length - binding.annealLength);
        const liveTmResult = await calculateTmForSequence(annealSequence, inferSequenceTypeFromSequence(annealSequence));
        if (!addOwner.isCurrent()) return;
        onAddPrimer(buildLibrarySequencePrimer({
            name: libPrimer.name, sequence: libPrimer.sequence, sequenceType: libPrimer.sequence_type,
            binding, bindingStrand: libPrimer.binding_strand, liveTmResult, annealSequence, tmSettings,
            sequenceLength: sequenceData.sequence.length, circular: sequenceData.circular,
        }));
    };

    const handleToggleFavorite = async (primerId: string) => {
        try { await togglePrimerFavorite(primerId); void currentLoadLibrary.current(); }
        catch (toggleError) { setError(toggleError instanceof Error ? toggleError.message : 'Failed to update primer favorite status.'); }
    };

    const handleDeleteFromLibrary = async (primerId: string) => {
        try { await deletePrimerApi(primerId); void currentLoadLibrary.current(); }
        catch (deleteError) { setError(deleteError instanceof Error ? deleteError.message : 'Failed to delete primer from library.'); }
    };

    return {
        ...designAndQc,
        newPrimerName, setNewPrimerName, newPrimerSeq, setNewPrimerSeq, isReverse, setIsReverse,
        selectionPrimerDraft, setSelectionPrimerDraft, hoveredPrimerId, setHoveredPrimerId,
        activeTab, setActiveTab, libraryPrimers, libraryLoading, libraryHasMore,
        librarySearch, setLibrarySearch, showFavoritesOnly, setShowFavoritesOnly,
        saveToLibrary, setSaveToLibrary, addingPrimer, error, draftTmResult, draftTmLoading, draftQc,
        sequenceType, unitLabel, selectedRegion, cleanedDraftPrimer, draftBinding,
        loadLibrary, handleSelectionAsPrimer, addPrimer, highlightPrimer,
        addLibraryPrimerToSequence, handleToggleFavorite, handleDeleteFromLibrary,
    };
}
