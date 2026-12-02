import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useInputOwnership } from '../useInputOwnership';
import type { Primer } from '../../types';
import {
    calculatePrimerQc,
    calculatePrimerTm,
    createPrimer,
    deletePrimer as deletePrimerApi,
    designPrimers,
    fetchPrimers,
    togglePrimerFavorite,
    type Primer as LibraryPrimer,
    type PrimerCreate,
    type PrimerDesignResponse,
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
    buildDesignedPairPrimers,
    buildLibrarySequencePrimer,
    buildManualOrPinnedPrimer,
    type PrimerPanelProps,
    type PrimerPanelTab,
    type SelectionPrimerDraft,
} from './primerHelpers';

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
    const [error, setError] = useState<string | null>(null);
    const [draftTmState, setDraftTmState] = useState<{ token: object; value: PrimerTmResult | null } | null>(null);
    const [draftTmLoading, setDraftTmLoading] = useState(false);
    const [designTargetStart, setDesignTargetStart] = useState(1);
    const [designTargetEnd, setDesignTargetEnd] = useState(Math.min(sequenceData.sequence.length, 500));
    const [designPrimerMinLength, setDesignPrimerMinLength] = useState(20);
    const [designPrimerMaxLength, setDesignPrimerMaxLength] = useState(26);
    const [designProductMinLength, setDesignProductMinLength] = useState(120);
    const [designProductMaxLength, setDesignProductMaxLength] = useState(1200);
    const [designGcMin, setDesignGcMin] = useState(35);
    const [designGcMax, setDesignGcMax] = useState(65);
    const [designTargetTm, setDesignTargetTm] = useState(62);
    const [designTmDelta, setDesignTmDelta] = useState(3);
    const [designGcClampMin, setDesignGcClampMin] = useState(1);
    const [designMaxPolyX, setDesignMaxPolyX] = useState(4);
    const [designFlankSearch, setDesignFlankSearch] = useState(80);
    const [designMaxPairs, setDesignMaxPairs] = useState(8);
    const [designOverhangForward, setDesignOverhangForward] = useState('');
    const [designOverhangReverse, setDesignOverhangReverse] = useState('');
    const [designState, setDesignState] = useState<{ token: object; value: PrimerDesignResponse } | null>(null);
    const [designLoading, setDesignLoading] = useState(false);
    const [draftQc, setDraftQc] = useState<PrimerQcResponse['primers'][number]['qc'] | null>(null);
    const [sequenceQcState, setSequenceQcState] = useState<{ token: object; value: PrimerQcResponse } | null>(null);
    const [qcError, setQcError] = useState<string | null>(null);
    const [qcLoading, setQcLoading] = useState(false);

    const sequenceType: 'dna' | 'rna' = sequenceData.sequenceType === 'rna' ? 'rna' : 'dna';
    const qcRequestProfile = tmOptions?.qc_profile;
    const designRequestProfile = tmOptions?.design_profile;
    const qcOwner = useInputOwnership([sequenceData.sequence, sequenceData.circular, sequenceData.primers, sequenceType, qcRequestProfile]);
    const sequenceQc = sequenceQcState?.token === qcOwner.token ? sequenceQcState.value : null;
    useEffect(() => {
        setSelectionPrimerDraft(null);
    }, [sequenceData.sequence, sequenceData.circular, sequenceType]);

    const designOwner = useInputOwnership([sequenceData.sequence, sequenceData.name, sequenceData.circular, sequenceType, designTargetStart, designTargetEnd, designPrimerMinLength, designPrimerMaxLength, designProductMinLength, designProductMaxLength, designFlankSearch, designGcMin, designGcMax, designTargetTm, designTmDelta, designGcClampMin, designMaxPolyX, designMaxPairs, designOverhangForward, designOverhangReverse, tmSettings, designRequestProfile]);
    const designResult = designState?.token === designOwner.token ? designState.value : null;
    useEffect(() => { setDesignLoading(false); }, [designOwner.token]);
    const unitLabel = sequenceUnitLabel(sequenceType);

    const selectedRegion = useMemo(() => {
        const snapshot = createSelectionSnapshot(selection, sequenceData.sequence, sequenceData.circular);
        return snapshot ? { ...snapshot, start: snapshot.placement.start, end: snapshot.placement.end } : null;
    }, [selection, sequenceData.circular, sequenceData.sequence]);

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
    const qcOwnerRef = useRef(qcOwner);
    qcOwnerRef.current = qcOwner;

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

    useEffect(() => {
        const sequenceLength = sequenceData.sequence.length;
        if (sequenceLength === 0) {
            setDesignTargetStart(1);
            setDesignTargetEnd(1);
            return;
        }
        if (selectedRegion && !selectedRegion.placement.wrapsOrigin) {
            setDesignTargetStart(selectedRegion.start + 1);
            setDesignTargetEnd(selectedRegion.end);
            setDesignProductMinLength((current) => Math.max(current, selectedRegion.length + 40));
        } else {
            setDesignTargetStart((current) => Math.max(1, Math.min(current, sequenceLength)));
            setDesignTargetEnd((current) => Math.max(1, Math.min(current, sequenceLength)));
        }
        setDesignState(null);
    }, [selectedRegion, sequenceData.sequence.length]);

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
        if (!qcRequestProfile || activeTab !== 'sequence' || !cleanedDraftPrimer || !isValidNucleotideSequence(cleanedDraftPrimer)) return;
        let cancelled = false;
        const controller = new AbortController();
        const timer = window.setTimeout(async () => {
            const response = await calculatePrimerQc({
                profile: qcRequestProfile,
                primers: [{ sequence: cleanedDraftPrimer, sequence_type: inferSequenceTypeFromSequence(cleanedDraftPrimer) }],
                template_sequence: sequenceData.sequence,
                template_sequence_type: sequenceType,
                template_is_circular: sequenceData.circular,
                include_pairwise: false,
            }, controller.signal).catch(() => null);
            if (!cancelled) setDraftQc(response?.data.primers[0]?.qc || null);
        }, 250);
        return () => { cancelled = true; controller.abort(); window.clearTimeout(timer); };
    }, [activeTab, cleanedDraftPrimer, sequenceData.circular, sequenceData.sequence, sequenceType, qcRequestProfile]);

    useEffect(() => {
        if (activeTab !== 'qc') return;
        const activeQcOwner = qcOwnerRef.current;
        setSequenceQcState(null);
        setQcError(null);
        setQcLoading(false);
        if (!qcRequestProfile) return;
        const primers = sequenceData.primers || [];
        if (primers.length === 0) {
            setSequenceQcState({ token: activeQcOwner.token, value: { profile: qcRequestProfile, primers: [], pairwise: [] } });
            return;
        }
        let cancelled = false;
        const controller = new AbortController();
        setQcLoading(true);
        setQcError(null);
        setSequenceQcState(null);
        void calculatePrimerQc({
            profile: qcRequestProfile,
            primers: primers.map((primer) => ({
                id: primer.id,
                name: primer.name,
                sequence: primer.sequence,
                sequence_type: primer.sequenceType || inferSequenceTypeFromSequence(primer.sequence),
                ...(primer.binding_status !== 'needs_review' ? {
                    intended_binding_start: primer.start,
                    intended_binding_end: primer.end,
                    intended_binding_strand: primer.strand,
                } : {}),
            })),
            template_sequence: sequenceData.sequence,
            template_sequence_type: sequenceType,
            template_is_circular: sequenceData.circular,
            include_pairwise: true,
        }, controller.signal).then((response) => {
            if (!cancelled) setSequenceQcState({ token: activeQcOwner.token, value: response.data });
        }).catch((err) => {
            if (!cancelled && activeQcOwner.isCurrent()) {
                setSequenceQcState(null);
                setQcError(err instanceof Error ? err.message : 'Primer QC failed. Retry to calculate current results.');
            }
        }).finally(() => {
            if (!cancelled) setQcLoading(false);
        });
        return () => { cancelled = true; controller.abort(); };
    }, [activeTab, sequenceData.circular, sequenceData.primers, sequenceData.sequence, sequenceType, qcRequestProfile]);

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
        const cleanedPrimer = cleanNucleotideSequence(newPrimerSeq);
        if (!cleanedPrimer || cleanedPrimer.length < 10) return;
        if (!isValidNucleotideSequence(newPrimerSeq)) { setError('Primer contains invalid nucleotide characters.'); return; }
        setError(null);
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

    const useSelectionAsDesignTarget = () => {
        if (!selectedRegion || selectedRegion.placement.wrapsOrigin) return;
        setDesignTargetStart(selectedRegion.start + 1);
        setDesignTargetEnd(selectedRegion.end);
        setDesignProductMinLength(Math.max(selectedRegion.length + 40, 120));
        setDesignProductMaxLength(Math.max(selectedRegion.length + 400, 600));
        setDesignState(null);
    };

    const designController = useRef<AbortController | null>(null);
    useEffect(() => () => designController.current?.abort(), [designOwner.token]);

    const runPrimerDesign = async () => {
        if (!designRequestProfile) { setError('Primer design settings are unavailable from the server.'); return; }
        if (sequenceType !== 'dna') { setError('PCR primer design requires DNA. Supply the intended cDNA sequence; reverse transcription is not modeled.'); return; }
        if (!sequenceData.sequence) return;
        designController.current?.abort();
        const controller = new AbortController();
        designController.current = controller;
        setDesignLoading(true);
        setError(null);
        try {
            const response = await designPrimers({
                search_profile: designRequestProfile,
                name: sequenceData.name,
                sequence: sequenceData.sequence,
                sequence_type: sequenceType,
                is_circular: sequenceData.circular,
                target_start: Math.max(0, designTargetStart - 1),
                target_end: Math.max(designTargetStart, designTargetEnd),
                primer_min_length: designPrimerMinLength,
                primer_max_length: designPrimerMaxLength,
                product_min_length: designProductMinLength,
                product_max_length: designProductMaxLength,
                flank_search_span: designFlankSearch,
                gc_min_percent: designGcMin,
                gc_max_percent: designGcMax,
                tm_target_c: designTargetTm,
                tm_max_delta_c: designTmDelta,
                gc_clamp_min: designGcClampMin,
                max_poly_x: designMaxPolyX,
                max_pairs: designMaxPairs,
                overhang_forward: designOverhangForward,
                overhang_reverse: designOverhangReverse,
                tm_settings: tmSettings,
            }, controller.signal);
            if (!controller.signal.aborted && designOwner.isCurrent()) setDesignState({ token: designOwner.token, value: response.data });
        } catch (designError) {
            if (!controller.signal.aborted && designOwner.isCurrent()) setError(designError instanceof Error ? designError.message : 'Primer design failed');
        } finally {
            if (!controller.signal.aborted && designOwner.isCurrent()) setDesignLoading(false);
        }
    };

    const addDesignedPair = (pair: NonNullable<PrimerDesignResponse['pairs']>[number]) => {
        const pairPrimers = buildDesignedPairPrimers({
            pair, sequenceName: sequenceData.name, sequenceLength: sequenceData.sequence.length,
            circular: sequenceData.circular, sequenceType, tmSettings,
        });
        if (onAddPrimers) onAddPrimers(pairPrimers);
        else pairPrimers.forEach(onAddPrimer);
    };

    const handleToggleFavorite = async (primerId: string) => {
        try { await togglePrimerFavorite(primerId); void currentLoadLibrary.current(); }
        catch (toggleError) { console.error('Failed to toggle favorite:', toggleError); }
    };

    const handleDeleteFromLibrary = async (primerId: string) => {
        try { await deletePrimerApi(primerId); void currentLoadLibrary.current(); }
        catch (deleteError) { console.error('Failed to delete primer:', deleteError); }
    };

    return {
        newPrimerName, setNewPrimerName, newPrimerSeq, setNewPrimerSeq, isReverse, setIsReverse,
        selectionPrimerDraft, setSelectionPrimerDraft, hoveredPrimerId, setHoveredPrimerId,
        activeTab, setActiveTab, libraryPrimers, libraryLoading, libraryHasMore,
        librarySearch, setLibrarySearch, showFavoritesOnly, setShowFavoritesOnly,
        saveToLibrary, setSaveToLibrary, error, draftTmResult, draftTmLoading,
        designTargetStart, setDesignTargetStart, designTargetEnd, setDesignTargetEnd,
        designPrimerMinLength, setDesignPrimerMinLength, designPrimerMaxLength, setDesignPrimerMaxLength,
        designProductMinLength, setDesignProductMinLength, designProductMaxLength, setDesignProductMaxLength,
        designGcMin, setDesignGcMin, designGcMax, setDesignGcMax, designTargetTm, setDesignTargetTm,
        designTmDelta, setDesignTmDelta, designGcClampMin, setDesignGcClampMin,
        designMaxPolyX, setDesignMaxPolyX, designFlankSearch, setDesignFlankSearch,
        designMaxPairs, setDesignMaxPairs, designOverhangForward, setDesignOverhangForward,
        designOverhangReverse, setDesignOverhangReverse, designResult, designLoading,
        draftQc, sequenceQc, qcError, qcLoading, sequenceType, qcRequestProfile, designRequestProfile,
        unitLabel, selectedRegion, cleanedDraftPrimer, draftBinding,
        loadLibrary, handleSelectionAsPrimer, addPrimer, highlightPrimer,
        addLibraryPrimerToSequence, useSelectionAsDesignTarget, runPrimerDesign,
        addDesignedPair, handleToggleFavorite, handleDeleteFromLibrary,
    };
}
