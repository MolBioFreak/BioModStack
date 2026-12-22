import { useEffect, useRef, useState } from 'react';
import { useInputOwnership } from '../useInputOwnership';
import type { Primer, SequenceData } from '../../types';
import {
    calculatePrimerQc,
    designPrimers,
    type PrimerDesignResponse,
    type PrimerQcResponse,
    type PrimerTmOptionsResponse,
    type PrimerTmSettings,
} from '../../../../lib/api';
import { inferSequenceTypeFromSequence } from '../../utils/nucleotides';
import type { SelectionSnapshot } from '../../utils/selectionActions';
import { buildDesignedPairPrimers, type PrimerPanelTab } from './primerHelpers';

interface UsePrimerDesignAndQcArgs {
    sequenceData: SequenceData;
    sequenceType: 'dna' | 'rna';
    activeTab: PrimerPanelTab;
    selectedRegion: (SelectionSnapshot & { start: number; end: number }) | null;
    tmOptions?: PrimerTmOptionsResponse | null;
    tmSettings: PrimerTmSettings;
    onAddPrimer: (primer: Primer) => void;
    onAddPrimers?: (primers: Primer[]) => void;
    setError: (error: string | null) => void;
}

export function usePrimerDesignAndQc({
    sequenceData,
    sequenceType,
    activeTab,
    selectedRegion,
    tmOptions,
    tmSettings,
    onAddPrimer,
    onAddPrimers,
    setError,
}: UsePrimerDesignAndQcArgs) {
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
    const [sequenceQcState, setSequenceQcState] = useState<{ token: object; value: PrimerQcResponse } | null>(null);
    const [qcError, setQcError] = useState<string | null>(null);
    const [qcLoading, setQcLoading] = useState(false);

    const qcRequestProfile = tmOptions?.qc_profile;
    const designRequestProfile = tmOptions?.design_profile;
    const qcOwner = useInputOwnership([sequenceData.sequence, sequenceData.circular, sequenceData.primers, sequenceType, qcRequestProfile]);
    const qcOwnerRef = useRef(qcOwner);
    qcOwnerRef.current = qcOwner;
    const sequenceQc = sequenceQcState?.token === qcOwner.token ? sequenceQcState.value : null;

    const designOwner = useInputOwnership([
        sequenceData.sequence, sequenceData.name, sequenceData.circular, sequenceType,
        designTargetStart, designTargetEnd, designPrimerMinLength, designPrimerMaxLength,
        designProductMinLength, designProductMaxLength, designFlankSearch, designGcMin, designGcMax,
        designTargetTm, designTmDelta, designGcClampMin, designMaxPolyX, designMaxPairs,
        designOverhangForward, designOverhangReverse, tmSettings, designRequestProfile,
    ]);
    const designResult = designState?.token === designOwner.token ? designState.value : null;
    useEffect(() => { setDesignLoading(false); }, [designOwner.token]);

    useEffect(() => {
        const sequenceLength = sequenceData.sequence.length;
        if (sequenceLength === 0) {
            setDesignTargetStart(1);
            setDesignTargetEnd(1);
            return;
        }
        if (selectedRegion && !selectedRegion.placement.wrapsOrigin) {
            const nextMin = Math.max(selectedRegion.length + 40, 120);
            setDesignTargetStart(selectedRegion.start + 1);
            setDesignTargetEnd(selectedRegion.end);
            setDesignProductMinLength(nextMin);
            setDesignProductMaxLength((current) => Math.max(current, nextMin + 200));
        } else {
            setDesignTargetStart((current) => Math.max(1, Math.min(current, sequenceLength)));
            setDesignTargetEnd((current) => Math.max(1, Math.min(current, sequenceLength)));
        }
        setDesignState(null);
    }, [selectedRegion, sequenceData.sequence.length]);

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

    return {
        designTargetStart, setDesignTargetStart, designTargetEnd, setDesignTargetEnd,
        designPrimerMinLength, setDesignPrimerMinLength, designPrimerMaxLength, setDesignPrimerMaxLength,
        designProductMinLength, setDesignProductMinLength, designProductMaxLength, setDesignProductMaxLength,
        designGcMin, setDesignGcMin, designGcMax, setDesignGcMax, designTargetTm, setDesignTargetTm,
        designTmDelta, setDesignTmDelta, designGcClampMin, setDesignGcClampMin,
        designMaxPolyX, setDesignMaxPolyX, designFlankSearch, setDesignFlankSearch,
        designMaxPairs, setDesignMaxPairs, designOverhangForward, setDesignOverhangForward,
        designOverhangReverse, setDesignOverhangReverse, designResult, designLoading,
        sequenceQc, qcError, qcLoading, qcRequestProfile, designRequestProfile,
        useSelectionAsDesignTarget, runPrimerDesign, addDesignedPair,
    };
}
