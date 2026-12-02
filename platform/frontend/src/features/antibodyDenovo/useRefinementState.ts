import { useEffect, useMemo, useState } from 'react';
import type { Location } from 'react-router-dom';
import {
    clearAntibodyRefinementLaunchState,
    loadAntibodyRefinementLaunchState,
    saveAntibodyRefinementLaunchState,
    type AntibodyRefinementLaunchState,
} from '../../lib/refinementLaunchState';
import type {
    CdrIndelConfig,
    ManualMutagenesisConfig,
    MutagenesisLaunchMode,
    MutagenesisMethod,
    RefinementPreset,
} from './types';

export const useRefinementState = (location: Location) => {
    const refinementQueryEnabled = useMemo(
        () => new URLSearchParams(location.search).get('refinement') === '1',
        [location.search]
    );
    const routeRefinementState = (location.state as AntibodyRefinementLaunchState | null) ?? null;
    const storedRefinementState = useMemo(
        () => (refinementQueryEnabled ? loadAntibodyRefinementLaunchState() : null),
        [refinementQueryEnabled]
    );
    const refinementState = useMemo<AntibodyRefinementLaunchState | null>(() => {
        if (!refinementQueryEnabled && !routeRefinementState?.refinementMode) {
            return null;
        }
        const merged = {
            ...(storedRefinementState || {}),
            ...(routeRefinementState || {}),
            refinementMode: true,
        };
        const hasLaunchSource = Boolean(merged.sourceJobId) && (
            Boolean(merged.selectedDesignIds?.length)
            || Boolean(merged.reviewFilterSetId)
            || Boolean(merged.sourceSavedFilterSetId)
        );
        return hasLaunchSource ? merged : null;
    }, [refinementQueryEnabled, routeRefinementState, storedRefinementState]);

    useEffect(() => {
        if (refinementState?.refinementMode) {
            saveAntibodyRefinementLaunchState(refinementState);
            return;
        }
        if (refinementQueryEnabled) {
            clearAntibodyRefinementLaunchState();
        }
    }, [refinementQueryEnabled, refinementState]);

    const isRefinementMode = !!refinementState?.refinementMode;
    const refinementParentJobId = refinementState?.sourceJobId;
    const refinementDesignIds = refinementState?.selectedDesignIds;
    const refinementSavedFilterSetId = refinementState?.reviewFilterSetId || refinementState?.sourceSavedFilterSetId || undefined;
    const refinementSavedFilterSetName = refinementState?.reviewFilterSetName || refinementState?.sourceSavedFilterSetName || undefined;
    const refinementSavedFilterSetCreatedAt = refinementState?.reviewFilterSetCreatedAt || refinementState?.sourceSavedFilterSetCreatedAt || undefined;
    const refinementSavedFilterSetDesignCount = refinementState?.reviewFilterSetDesignCount ?? refinementState?.sourceSavedFilterSetDesignCount ?? undefined;
    const refinementSourceArtifactGroup = refinementState?.sourceArtifactGroup;
    const refinementSourceOutputSourceFilter = refinementState?.sourceOutputSourceFilter;
    const refinementSourceSortField = refinementState?.sourceSortField;
    const refinementSourceSortDir = refinementState?.sourceSortDir;
    const refinementSourceVisibleCount = refinementState?.sourceVisibleCount;
    const refinementSourceTotalCount = refinementState?.sourceTotalCount;
    const refinementInputCount = refinementDesignIds?.length ?? refinementSavedFilterSetDesignCount ?? 0;
    const refinementReviewFilterSetId = refinementDesignIds?.length ? undefined : refinementSavedFilterSetId;
    const refinementHasLaunchSource = refinementInputCount > 0 && (!!refinementDesignIds?.length || !!refinementReviewFilterSetId);
    const refinementSourceLabel = refinementSourceArtifactGroup === 'raw'
        ? 'Raw RF review set'
        : refinementSourceArtifactGroup === 'filtered'
            ? 'Screened RF review set'
            : refinementSavedFilterSetName
                ? `saved dataset '${refinementSavedFilterSetName}'`
                : refinementSourceOutputSourceFilter && refinementSourceOutputSourceFilter !== 'all'
                    ? `${refinementSourceOutputSourceFilter} output set`
                    : 'selected output set';
    const refinementSavedFilterSetCreatedLabel = useMemo(() => {
        if (!refinementSavedFilterSetCreatedAt) return null;
        const parsed = new Date(refinementSavedFilterSetCreatedAt);
        if (Number.isNaN(parsed.getTime())) return refinementSavedFilterSetCreatedAt;
        return parsed.toLocaleString();
    }, [refinementSavedFilterSetCreatedAt]);

    const refinementSourceIsPpiFlow = isRefinementMode && refinementSourceOutputSourceFilter === 'ppiflow';
    const refinementBlocksImmediatePpiFlowBackbone = isRefinementMode && (
        refinementSourceOutputSourceFilter === 'boltzgen'
        || refinementSourceOutputSourceFilter === 'caliby'
        || refinementSourceOutputSourceFilter === 'fampnn'
        || refinementSourceOutputSourceFilter === 'validation'
    );

    const [refinementPreset, setRefinementPreset] = useState<RefinementPreset>(isRefinementMode ? 'full_loop' : 'custom');
    const [useManualMutagenesis, setUseManualMutagenesis] = useState(false);
    const [mutagenesisMethod, setMutagenesisMethod] = useState<MutagenesisMethod>('explicit_substitutions');
    const [mutagenesisLaunchMode, setMutagenesisLaunchMode] = useState<MutagenesisLaunchMode>('seeded_refinement');
    const [manualMutagenesisConfig, setManualMutagenesisConfig] = useState<ManualMutagenesisConfig>({
        chain_id: '',
        mutation_sets_text: '',
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });
    const [cdrIndelConfig, setCdrIndelConfig] = useState<CdrIndelConfig>({
        loop_ids: ['H1', 'H2', 'H3'],
        variants_per_design: 5,
        allow_insertions: true,
        allow_deletions: true,
        indel_sizes: [1, 2],
        indel_probability: 0.1,
        allowed_aas: [],
        blocked_aas: [],
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });

    return {
        refinementState,
        isRefinementMode,
        refinementParentJobId,
        refinementDesignIds,
        refinementSavedFilterSetId,
        refinementSavedFilterSetName,
        refinementSavedFilterSetCreatedLabel,
        refinementSourceArtifactGroup,
        refinementSourceOutputSourceFilter,
        refinementSourceSortField,
        refinementSourceSortDir,
        refinementSourceVisibleCount,
        refinementSourceTotalCount,
        refinementInputCount,
        refinementReviewFilterSetId,
        refinementHasLaunchSource,
        refinementSourceLabel,
        refinementSourceIsPpiFlow,
        refinementBlocksImmediatePpiFlowBackbone,
        refinementPreset,
        setRefinementPreset,
        useManualMutagenesis,
        setUseManualMutagenesis,
        mutagenesisMethod,
        setMutagenesisMethod,
        mutagenesisLaunchMode,
        setMutagenesisLaunchMode,
        manualMutagenesisConfig,
        setManualMutagenesisConfig,
        cdrIndelConfig,
        setCdrIndelConfig,
    };
};
