import { getModelByNumber, type Chain, type ParsedPDB } from '../../utils/pdbUtils';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { QualitySettings } from '../../components/QualitySettingsPanel';
import { buildAvailableResidueKeySet } from './helpers';
import {
    buildBoltzgenWorkflowRequest,
    buildPpiFlowWorkflowRequest,
    type BoltzgenParamsInput,
    type PpiFlowGeneratorParamsInput,
} from './generatorPayloads';
import {
    buildPipelineWorkflowRequest,
    type PipelineWorkflowRequestInput,
} from './pipelineRequest';
import type { DeNovoGenerator, SeqDesigner } from './types';

export interface ValidateWorkflowDraftInput {
    isRefinementMode: boolean;
    deNovoGenerator: DeNovoGenerator | null;
    deNovoDownstreamLocked: boolean;
    hasEnabledDeNovoDownstreamStages: boolean;
    parsedTargetStructure: ParsedPDB | null;
    selectedTargetModel: number | null;
    selectedChain: string | null;
    selectedResidues: Set<string>;
    effectiveSeqDesigner: SeqDesigner;
    fampnnError: string;
    targetPdb: File | null;
    targetSource: Omit<SelectedTarget, 'file'> | null;
    uploadedPath: string | null;
    skipRFantibody: boolean;
    rfantibodyInputPdbs: string;
    skipFampnn: boolean;
    fampnnCollectedPdbs: string;
    qualitySettings: QualitySettings;
    resolvedFampnnCheckpoint: string;
    runPpiFlowMaturation: boolean;
    useManualMutagenesis: boolean;
    anyPpiFlowStageEnabled: boolean;
    effectiveRunStructureValidation: boolean;
    effectiveRunFrustratometer: boolean;
}

export const validateWorkflowDraft = (
    input: ValidateWorkflowDraftInput,
): { skippingEarlySteps: boolean; hasResolvedTarget: boolean } => {
    if (!input.isRefinementMode && !input.deNovoGenerator) {
        throw new Error('Saved generator is not available in this launcher. Choose a supported generator explicitly; no engine has been substituted.');
    }
    if (input.deNovoDownstreamLocked && input.hasEnabledDeNovoDownstreamStages) {
        throw new Error('This generator runs as a standalone scientific route. Deselect initial downstream stages or choose a compatible generator; requested stages cannot be silently discarded.');
    }
    if (input.parsedTargetStructure && !input.isRefinementMode) {
        const model = getModelByNumber(input.parsedTargetStructure, input.selectedTargetModel);
        if (!model) throw new Error('The saved target conformation is absent; explicitly choose an available model.');
        if (input.selectedChain && !model.chains.some((chain) => chain.id === input.selectedChain)) {
            throw new Error('The saved target chain is absent; explicitly choose an available chain.');
        }
        const available = buildAvailableResidueKeySet(model.chains);
        if ([...input.selectedResidues].some((key) => !available.has(key))) {
            throw new Error('Saved hotspots are absent from the selected target; repair the selection before launch.');
        }
    }
    if (input.effectiveSeqDesigner === 'fampnn' && input.fampnnError) throw new Error(input.fampnnError);
    const skippingEarlySteps = false;
    const runSequenceDesign = input.effectiveSeqDesigner !== 'none';
    const requiresTargetAndEpitope =
        !input.isRefinementMode &&
        input.deNovoGenerator !== 'ppiflow' &&
        !skippingEarlySteps;
    const hasResolvedTarget = Boolean(input.targetPdb || input.targetSource?.path || input.uploadedPath);

    if (requiresTargetAndEpitope && !hasResolvedTarget) {
        throw new Error('Please upload a target PDB file');
    }
    if (requiresTargetAndEpitope && input.selectedResidues.size === 0) {
        throw new Error('Please select at least one epitope residue');
    }

    if (!input.isRefinementMode) {
        if (input.skipRFantibody && !input.rfantibodyInputPdbs.trim()) {
            throw new Error('Please provide a path to backbone PDBs for Skip RFantibody');
        }
        if (input.skipFampnn && !input.fampnnCollectedPdbs.trim()) {
            throw new Error('Please provide a path to sequenced PDBs for Skip FAMPNN');
        }
    }
    const fampnnCheckpointSpecified = Boolean(
        input.qualitySettings.fampnn_checkpoint_path.trim() || input.resolvedFampnnCheckpoint.trim()
    );
    const needsFampnnCheckpoint =
        input.effectiveSeqDesigner === 'fampnn' ||
        (input.runPpiFlowMaturation && input.qualitySettings.maturation_redesign_enabled !== false);
    if (needsFampnnCheckpoint && !fampnnCheckpointSpecified) {
        throw new Error('Please choose FAMPNN weights or provide a checkpoint path before submitting.');
    }

    if (
        input.isRefinementMode &&
        !input.useManualMutagenesis &&
        !runSequenceDesign &&
        !input.anyPpiFlowStageEnabled &&
        !input.effectiveRunStructureValidation &&
        !input.effectiveRunFrustratometer
    ) {
        throw new Error('Enable at least one refinement stage before launching.');
    }

    return { skippingEarlySteps, hasResolvedTarget };
};

export interface WorkflowRequestPreviewInput {
    validateInput: ValidateWorkflowDraftInput;
    pipelineInput: PipelineWorkflowRequestInput;
    boltzgenInput: BoltzgenParamsInput;
    ppiflowInput: PpiFlowGeneratorParamsInput;
    parsedChains: Chain[];
    customFrameworkFile: File | null;
    customFrameworkPath: string | null;
    sabdabFramework: SelectedFramework | null;
    ppiflowSeedInputDir: string;
    ppiflowSeedComplexPath: string | null;
}

export const buildWorkflowRequestPreview = (input: WorkflowRequestPreviewInput) => {
    if (input.validateInput.isRefinementMode) return null;
    try {
        const { skippingEarlySteps, hasResolvedTarget } = validateWorkflowDraft(input.validateInput);
        const {
            selectedChain, parsedTargetStructure, targetSource, uploadedPath,
            skipRFantibody, rfantibodyInputPdbs, fampnnCollectedPdbs, selectedResidues, deNovoGenerator,
        } = input.validateInput;
        if (selectedChain && (input.parsedChains.length > 1 || (parsedTargetStructure?.models.length ?? 0) > 1)) return null;
        const pdbPath = targetSource?.path || uploadedPath || (skippingEarlySteps
            ? (skipRFantibody ? rfantibodyInputPdbs : fampnnCollectedPdbs) : undefined);
        if (hasResolvedTarget && !pdbPath) return null;
        const epitopeString = Array.from(selectedResidues).sort().join(',');
        const roundAttachment = input.pipelineInput.legacyBinderRoundMode
            ? { legacyBinderRoundMode: true as const, binderRound: input.pipelineInput.binderRound }
            : { legacyBinderRoundMode: false as const, initialInvocationDraft: input.pipelineInput.initialInvocationDraft };
        if (deNovoGenerator === 'boltzgen') {
            if (!pdbPath || (input.boltzgenInput.boltzgenUseFrameworkTemplate && input.boltzgenInput.boltzgenScaffoldSource === 'selected_scaffold' && !input.sabdabFramework?.pdbCode && !input.customFrameworkPath)) return null;
            return buildBoltzgenWorkflowRequest(
                input.pipelineInput.jobName,
                input.pipelineInput.pinnedGpus,
                roundAttachment,
                input.boltzgenInput,
                pdbPath,
                epitopeString,
            );
        }
        if (deNovoGenerator === 'ppiflow') {
            const seedInputDir = input.ppiflowSeedInputDir.trim();
            const seedComplexPath = input.ppiflowSeedComplexPath?.trim();
            if (!seedInputDir && !seedComplexPath) return null;
            return buildPpiFlowWorkflowRequest(
                input.pipelineInput.jobName,
                input.pipelineInput.pinnedGpus,
                roundAttachment,
                input.ppiflowInput,
                pdbPath,
                epitopeString,
                seedInputDir ? { seedInputDir } : { seedComplexPath },
            );
        }
        const { frameworkType } = input.pipelineInput;
        const frameworkPath = frameworkType === 'sabdab'
            ? input.sabdabFramework?.filePath || input.customFrameworkPath
            : input.customFrameworkPath;
        if (frameworkType === 'custom' && input.customFrameworkFile && !frameworkPath) return null;
        if (frameworkType === 'sabdab' && !frameworkPath) return null;
        return buildPipelineWorkflowRequest(
            input.pipelineInput,
            pdbPath,
            epitopeString,
            frameworkPath,
            frameworkType === 'sabdab' ? 'custom' : frameworkType,
            frameworkType === 'sabdab' ? (!input.sabdabFramework?.lChain ? 'vhh' : 'fab') : frameworkType === 'nanobody' ? 'vhh' : 'scfv',
        );
    } catch {
        return null;
    }
};
