import { useEffect, useMemo, useRef, useState } from 'react';
import type { UserTemplate } from '../../lib/api';
import type { BC2Inventory, BC2Request, BC2Section } from '../../components/BindCraft2Settings';
import { bc2DisplaySelectors, useBC2LeafDiscovery } from '../../lib/bc2LeafDisplay';
import type { BC2InitialSources } from '../../lib/bindcraft2StructureInputs';
import type { BinderNativeRoute } from '../../components/BinderGeneratorChooser';
import type { BC2CampaignPreview } from '../../lib/bindcraft2AuthoringApi';
import { createShellPreviewAttempt } from '../../lib/binderShell';
import type { binderShellError } from '../../lib/launchRecipeErrors';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { ParsedPDB } from '../../utils/pdbUtils';
import type { DeNovoGenerator, FrameworkType } from './types';

interface UseBindCraft2StateParams {
    initialValues?: Record<string, UntypedApiValue>;
    deNovoGenerator: DeNovoGenerator | null;
    targetSource: Omit<SelectedTarget, 'file'> | null;
    targetPdb: File | null;
    uploadedPath: string | null;
    uploadedFile: File | null;
    frameworkType: FrameworkType;
    sabdabFramework: SelectedFramework | null;
    customFrameworkPath: string | null;
    customFrameworkFile: File | null;
    selectedChain: string | null;
    selectedResidues: Set<string>;
    availableTargetModelsCount: number;
    activeTargetModel: ParsedPDB['models'][number] | null;
    frameworkPdbUrl: string | null;
    targetFormat: 'pdb' | 'cif';
}

export const useBindCraft2State = (params: UseBindCraft2StateParams) => {
    const [bc2Settings, setBc2Settings] = useState<BC2Request>(() =>
        params.initialValues?.bindcraft2_settings &&
        typeof params.initialValues.bindcraft2_settings === 'object' &&
        !Array.isArray(params.initialValues.bindcraft2_settings)
            ? params.initialValues.bindcraft2_settings as BC2Request
            : {}
    );
    const [bc2Inventory, setBc2Inventory] = useState<BC2Inventory | null>(null);
    const [bc2Section, setBc2Section] = useState<BC2Section>('sources');
    const [bc2LaunchAvailable, setBc2LaunchAvailable] = useState<boolean | undefined>(undefined);
    const [bc2DiscoveryError, setBc2DiscoveryError] = useState<string | null>(null);
    const [bc2SubmitError, setBc2SubmitError] = useState<string | null>(null);
    const [bc2ErrorLocation, setBc2ErrorLocation] = useState<ReturnType<typeof binderShellError> | null>(null);
    const [bc2Preview, setBc2Preview] = useState<{ identity: string; revision: number; data: BC2CampaignPreview } | null>(null);
    const [bc2PreviewBusy, setBc2PreviewBusy] = useState(false);
    const previewAttempts = useRef(createShellPreviewAttempt());
    const [templateIntent, setTemplateIntent] = useState<'browse' | 'save'>('browse');
    const [incompatibleTemplate, setIncompatibleTemplate] = useState<UserTemplate | null>(null);
    const keepLibraryOpen = useRef(false);
    const [pendingNativeRoute, setPendingNativeRoute] = useState<BinderNativeRoute | null>(null);
    const [nativeScaffoldHandoff, setNativeScaffoldHandoff] = useState(false);

    const requestedBc2Settings: BC2Request = { subbatch_size: null, ...bc2Settings };
    const bc2RequestIdentity = JSON.stringify(requestedBc2Settings);
    const [bc2RequestRevision, setBc2RequestRevision] = useState({ identity: bc2RequestIdentity, revision: 0 });
    if (bc2RequestRevision.identity !== bc2RequestIdentity) {
        setBc2RequestRevision({
            identity: bc2RequestIdentity,
            revision: bc2RequestRevision.revision + 1,
        });
    }
    const currentBc2Revision = bc2RequestRevision.identity === bc2RequestIdentity
        ? bc2RequestRevision.revision
        : bc2RequestRevision.revision + 1;
    const currentBc2Request = useRef({ identity: bc2RequestIdentity, revision: currentBc2Revision });
    useEffect(() => {
        currentBc2Request.current = { identity: bc2RequestIdentity, revision: currentBc2Revision };
    }, [bc2RequestIdentity, currentBc2Revision]);

    useEffect(() => {
        setBc2SubmitError(null);
        setBc2ErrorLocation(null);
        setBc2PreviewBusy(false);
    }, [bc2RequestIdentity]);

    const activeBc2Preview =
        bc2Preview?.identity === bc2RequestIdentity && bc2Preview.revision === currentBc2Revision
            ? bc2Preview.data
            : null;

    const bc2Discovery = useBC2LeafDiscovery<BC2Inventory>(
        params.deNovoGenerator === 'bindcraft2',
        bc2DisplaySelectors(bc2Settings, bc2Inventory),
    );
    useEffect(() => {
        if (bc2Discovery?.inventory) {
            setBc2Inventory(bc2Discovery.inventory);
            setBc2LaunchAvailable(bc2Discovery.launchAvailable);
            setBc2DiscoveryError(null);
        } else if (bc2Discovery?.error) {
            setBc2DiscoveryError(bc2Discovery.error);
        }
    }, [bc2Discovery]);

    const {
        targetSource,
        targetPdb,
        uploadedPath,
        uploadedFile,
        frameworkType,
        sabdabFramework,
        customFrameworkPath,
        customFrameworkFile,
        selectedChain,
        selectedResidues,
        availableTargetModelsCount,
        activeTargetModel,
        frameworkPdbUrl,
        targetFormat,
    } = params;

    const bc2InitialSources = useMemo<BC2InitialSources>(() => {
        const sourcePath = targetSource?.path || (uploadedFile === targetPdb ? uploadedPath : undefined);
        const hasTarget = Boolean(targetPdb || sourcePath || targetSource?.url);
        const selectedScaffold = frameworkType === 'sabdab' ? sabdabFramework : null;
        const scaffoldPath = selectedScaffold?.filePath || (frameworkType === 'custom' || selectedScaffold ? customFrameworkPath : undefined);
        const scaffoldFile = frameworkType === 'custom' ? customFrameworkFile : null;
        return {
            ...(hasTarget ? {
                target: {
                    file: targetPdb ?? undefined,
                    path: sourcePath || undefined,
                    url: targetSource?.url,
                    name: targetPdb?.name || targetSource?.name || 'Selected target',
                    document: targetSource?.document,
                    chains: selectedChain || undefined,
                    hotspots: selectedResidues.size ? [...selectedResidues].join(',') : undefined,
                    modelPdb: targetFormat === 'pdb' && availableTargetModelsCount > 1 ? activeTargetModel?.content : undefined,
                    ...(targetFormat === 'cif' && availableTargetModelsCount > 1 && activeTargetModel ? {
                        file: new File([activeTargetModel.content], `model-${activeTargetModel.modelNumber}.cif`),
                        path: undefined,
                        url: undefined,
                        derivedFrom: { ...targetSource, file: targetPdb ?? undefined, name: targetSource?.name || targetPdb?.name || 'Selected target' },
                        modelNumber: activeTargetModel.modelNumber,
                    } : {}),
                },
            } : {}),
            ...(scaffoldPath || scaffoldFile || selectedScaffold?.pdbContent ? {
                scaffold: {
                    path: scaffoldPath || undefined,
                    file: scaffoldFile ?? undefined,
                    url: frameworkPdbUrl || undefined,
                    pdbContent: selectedScaffold?.pdbContent || undefined,
                    name: selectedScaffold?.name || scaffoldFile?.name || 'Selected scaffold',
                },
            } : {}),
        };
    }, [
        targetSource,
        targetPdb,
        uploadedPath,
        uploadedFile,
        frameworkType,
        sabdabFramework,
        customFrameworkPath,
        customFrameworkFile,
        selectedChain,
        selectedResidues,
        availableTargetModelsCount,
        activeTargetModel,
        frameworkPdbUrl,
        targetFormat,
    ]);

    return {
        bc2Settings,
        setBc2Settings,
        bc2Inventory,
        bc2Section,
        setBc2Section,
        bc2LaunchAvailable,
        bc2DiscoveryError,
        bc2SubmitError,
        setBc2SubmitError,
        bc2ErrorLocation,
        setBc2ErrorLocation,
        bc2Preview,
        setBc2Preview,
        bc2PreviewBusy,
        setBc2PreviewBusy,
        previewAttempts,
        templateIntent,
        setTemplateIntent,
        incompatibleTemplate,
        setIncompatibleTemplate,
        keepLibraryOpen,
        pendingNativeRoute,
        setPendingNativeRoute,
        nativeScaffoldHandoff,
        setNativeScaffoldHandoff,
        requestedBc2Settings,
        bc2RequestIdentity,
        currentBc2Request,
        activeBc2Preview,
        bc2InitialSources,
    };
};
