import { lazy } from 'react';
import { nativeBinderDraft, type NativeBinderModel } from '../../lib/nativeBinderAuthoring';
import type { BinderNativeRoute, BinderSourceHandoff } from '../../components/BinderGeneratorChooser';
import { applyDeNovoGeneratorSelection, type ExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import { buildBinderNativeRouteDestination } from './jobSubmissionRouting';
import { FampnnAnalysisControls } from '../../components/FampnnAnalysisControls';
import { foldCpConfidenceCaveat, foldCpTopologyMeaning } from '../../components/FoldCpTopologyControl';
import { LigandSelector } from '../../components/LigandSelector';
import { ModelDocumentationLinks } from '../../components/ModelDocumentationLinks';
import { compactUiCopy, ParamField } from '../../components/ModelParameterField';
import { GenericFrustratometerControl } from './GenericTemplateConfigSection';
import { getModelDocumentationTopics } from './jobSubmissionHelpers';
import type { JobSubmissionState } from './useJobSubmissionState';

const CalibyNativeForm = lazy(() => import('../../components/CalibyNativeForm').then((m) => ({ default: m.CalibyNativeForm })));
const ProtonPottsSettings = lazy(() => import('../../components/ProtonPottsSettings').then((m) => ({ default: m.ProtonPottsSettings })));
const LigandMPNNDesignForm = lazy(() => import('../../components/LigandMPNNDesignForm').then((m) => ({ default: m.LigandMPNNDesignForm })));
const NativeBinderGeneration = lazy(() => import('../../components/NativeBinderGeneration').then((m) => ({ default: m.NativeBinderGeneration })));
const BinderRoundSettings = lazy(() => import('../../components/BinderRoundSettings').then((m) => ({ default: m.BinderRoundSettings })));

function collectParamTokens(raw: unknown): string[] {
    if (Array.isArray(raw)) {
        return raw.flatMap((item) => {
            if (typeof item === 'string') return item.trim() ? [item.trim()] : [];
            if (item && typeof item === 'object') {
                const ref = item as { authAsymId?: unknown; authSeqId?: unknown; insertionCode?: unknown };
                if (typeof ref.authAsymId === 'string' && ref.authAsymId.trim() && ref.authSeqId !== undefined && ref.authSeqId !== null) {
                    return [`${ref.authAsymId.trim()}:${ref.authSeqId}${typeof ref.insertionCode === 'string' ? ref.insertionCode : ''}`];
                }
            }
            return [];
        });
    }
    if (typeof raw === 'string' && raw.trim()) {
        return raw.split(/[,;\s]+/).map((token) => token.trim()).filter(Boolean);
    }
    return [];
}

function extractRoundHotspots(params: Record<string, UntypedApiValue>): string[] | undefined {
    for (const candidate of [
        params.selected_residues,
        params.specified_hotspots,
        params.target_binding_positions,
        params.boltzgen_target_binding_positions,
        params.binding_site_residues,
        params.boltzgen_binding_site_residues,
        params.target_pdb_inspection_residues,
        params.boltzgen_target_pdb_path_inspection_residues,
        params.opendde_target_structure_path_inspection_residues,
    ]) {
        const tokens = collectParamTokens(candidate);
        if (tokens.length > 0) return Array.from(new Set(tokens));
    }
    return undefined;
}

function extractRoundTargetChains(params: Record<string, UntypedApiValue>): string[] | undefined {
    for (const candidate of [
        params.target_chain,
        params.antigen_chain,
        params.target_chains,
        params.boltzgen_target_chains,
        params.opendde_target_chains,
        params.selected_chain,
    ]) {
        const tokens = collectParamTokens(candidate);
        if (tokens.length > 0) return Array.from(new Set(tokens));
    }
    return undefined;
}

interface ManualModelConfigSectionProps {
    state: JobSubmissionState;
}

export function ManualModelConfigSection({ state }: ManualModelConfigSectionProps) {
    const {
        wizardMode,
        selectedModel,
        selectedModelId,
        selectedModeId,
        selectedMode,
        isNativeBinderGeneration,
        hasProteinBinderRound,
        isCalibyNative,
        isLigandNative,
        jobName,
        setJobName,
        params,
        setParams,
        updateParam,
        binderNativeDrafts,
        saveBinderNativeDraft,
        binderDraftRef,
        setBinderInitialDraft,
        setClonedValues,
        setWizardMode,
        setSelectedTemplateId,
        setSelectedModelId,
        setSelectedModeId,
        setEngineChooserOpen,
        isSequenceContinuation,
        switchSequenceModel,
        nativeGenerationQuery,
        nativeGenerationInventory,
        visibleParams,
        groupedParams,
        showAdvanced,
        setShowAdvanced,
        setShowFileBrowser,
        setActiveSequenceField,
        setShowSequenceManager,
        setSequenceToSave,
        ligandPresets,
        usesFampnn,
        activeFampnnOverrides,
        setFampnnOverrides,
        ligands,
        setLigands,
    } = state;

    if (wizardMode !== 'manual' || !selectedModel) return null;

    const renderSequenceScalar = (param: UntypedApiValue) => (
        <ParamField
            key={param.name}
            param={param}
            params={params}
            updateParam={updateParam}
            setShowFileBrowser={setShowFileBrowser}
            setActiveSequenceField={setActiveSequenceField}
            setShowSequenceManager={setShowSequenceManager}
            setSequenceToSave={setSequenceToSave}
            ligandPresets={ligandPresets}
        />
    );

    return (
        <section className="animate-in fade-in slide-in-from-bottom-4 duration-500">
            <div className="bg-slate-800/30 border border-slate-700 rounded-xl p-6">
                <h2 className="text-lg font-semibold text-slate-200 mb-6 flex items-center gap-2">
                    <span className="w-1.5 h-6 bg-blue-500 rounded-full" />
                    {isNativeBinderGeneration ? 'De Novo Binder Design' : 'Configuration'}
                </h2>

                <ModelDocumentationLinks
                    topics={getModelDocumentationTopics(selectedModel)}
                    summary="Docs linked; launch controls here."
                    compact
                    className="mb-6"
                />

                <div className="space-y-6">
                    {(isCalibyNative || isLigandNative || ['protonpottsmpnn', 'proteinmpnn', 'fampnn', 'boltz_cp_experimental'].includes(selectedModelId ?? '')) && (
                        <label className="block text-sm text-slate-300">
                            Job name
                            <input
                                aria-label={selectedModelId === 'boltz_cp_experimental' ? 'Fold-CP job name' : 'Sequence job name'}
                                className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-900 p-3"
                                value={jobName}
                                onChange={(event) => setJobName(event.target.value)}
                            />
                        </label>
                    )}
                    {isNativeBinderGeneration && (
                        <label className="block text-sm text-[var(--text-secondary)]">
                            Job name
                            <input
                                aria-label="Native binder job name"
                                className="mt-2 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)] p-3 text-[var(--text-primary)]"
                                value={jobName}
                                onChange={(event) => {
                                    const name = event.target.value;
                                    setJobName(name);
                                    saveBinderNativeDraft(`${selectedModelId}:${selectedModeId}`, nativeBinderDraft(params, name));
                                }}
                            />
                        </label>
                    )}

                    {/* Mode Selection */}
                    <div>
                        <label className="block text-sm font-medium text-slate-400 mb-2">
                            Workflow Mode
                        </label>
                        <select
                            value={selectedModeId || ''}
                            onChange={(e) => {
                                const mode = e.target.value;
                                if (isSequenceContinuation && selectedModelId) {
                                    switchSequenceModel(selectedModelId, mode);
                                    return;
                                }
                                if (isNativeBinderGeneration) {
                                    saveBinderNativeDraft(`${selectedModelId}:${selectedModeId}`, nativeBinderDraft(params, jobName));
                                    const sourceContext = Object.fromEntries(Object.entries(params).filter(([key]) => [
                                        'target_pdb', 'target_source', 'target_model_number', 'selected_chain', 'selected_residues', 'binder_source_handoff', 'framework_pdb',
                                    ].includes(key) || /_source_reference$|_inspection_residues$|_inspection_view$/.test(key)));
                                    const draft = { ...sourceContext, ...binderNativeDrafts.current[`${selectedModelId}:${mode}`] };
                                    setClonedValues(draft);
                                    setParams(draft);
                                    setJobName(typeof draft.job_name === 'string' ? draft.job_name : '');
                                }
                                setSelectedModeId(mode);
                            }}
                            className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-blue-500 outline-none"
                        >
                            <option value="" disabled>Select a mode...</option>
                            {(selectedModel.modes || [])
                                .filter((mode: UntypedApiValue) => mode.id !== 'dna_complex' && !mode.selected_only && (!mode.compatibility_only || mode.id === selectedModeId))
                                .map((mode: UntypedApiValue) => (
                                    <option key={mode.id} value={mode.id}>
                                        {mode.name}
                                    </option>
                                ))}
                        </select>
                        {selectedMode && (
                            <p className="mt-2 text-sm text-slate-500">
                                {selectedMode.compatibility_only ? selectedMode.description : compactUiCopy(selectedMode.description, 120)}
                            </p>
                        )}
                    </div>

                    {isNativeBinderGeneration && selectedMode && (() => {
                        const currentSources = (): BinderSourceHandoff => {
                            const targetPath = typeof params.target_pdb === 'string' && params.target_pdb
                                ? params.target_pdb
                                : typeof params.boltzgen_target_pdb_path === 'string' && params.boltzgen_target_pdb_path
                                    ? params.boltzgen_target_pdb_path
                                    : typeof params.opendde_target_structure_path === 'string' && params.opendde_target_structure_path
                                        ? params.opendde_target_structure_path
                                        : '';
                            const frameworkPath = typeof params.framework_pdb === 'string' && params.framework_pdb
                                ? params.framework_pdb
                                : typeof params.scaffold_path === 'string' && params.scaffold_path
                                    ? params.scaffold_path
                                    : '';
                            const targetChain = typeof params.target_chain === 'string' && params.target_chain
                                ? params.target_chain
                                : typeof params.antigen_chain === 'string' && params.antigen_chain
                                    ? params.antigen_chain
                                    : typeof params.target_chains === 'string' && params.target_chains
                                        ? params.target_chains
                                        : typeof params.opendde_target_chains === 'string' && params.opendde_target_chains
                                            ? params.opendde_target_chains
                                            : undefined;
                            const targetRef = (typeof params.target_pdb === 'string' && params.target_pdb
                                ? params.target_pdb_source_reference
                                : typeof params.boltzgen_target_pdb_path === 'string' && params.boltzgen_target_pdb_path
                                    ? params.boltzgen_target_pdb_path_source_reference
                                    : typeof params.opendde_target_structure_path === 'string' && params.opendde_target_structure_path
                                        ? params.opendde_target_structure_path_source_reference
                                        : undefined) ?? params.target_source;
                            return {
                                ...(targetPath ? {
                                    target: {
                                        ...(targetRef ? { reference: targetRef } : {}),
                                        path: targetPath,
                                        name: targetRef?.name,
                                        modelNumber: params.target_model_number ?? targetRef?.modelNumber,
                                        ...(targetChain ? { chain: targetChain } : {}),
                                        ...(Array.isArray(params.selected_residues) ? { residues: params.selected_residues } : {}),
                                    },
                                } : {}),
                                ...(frameworkPath ? { framework: { path: frameworkPath, name: params.framework_pdb_source_reference?.name ?? params.scaffold_path_source_reference?.name } } : {}),
                            };
                        };
                        const handleOpenNativeRoute = (route: BinderNativeRoute) => {
                            saveBinderNativeDraft(`${selectedModelId}:${selectedModeId}`, nativeBinderDraft(params, jobName));
                            const handoffRoute: BinderNativeRoute = { ...route, sources: route.sources ?? currentSources() };
                            const destination = buildBinderNativeRouteDestination(handoffRoute, binderDraftRef.current ?? params, binderNativeDrafts.current);
                            setClonedValues(destination);
                            setParams(destination);
                            if (typeof destination.job_name === 'string') setJobName(destination.job_name);
                            if ('templateId' in route) {
                                setWizardMode('experimental');
                                setSelectedTemplateId(route.templateId);
                            } else {
                                setWizardMode('manual');
                                setSelectedTemplateId(null);
                                setSelectedModelId(route.modelId);
                                setSelectedModeId(route.mode);
                            }
                        };
                        const handleSelectGenerator = (engine: ExistingDeNovoGenerator) => {
                            if (engine === 'opendde_co') {
                                handleOpenNativeRoute({ modelId: 'opendde', mode: 'design_backbone' });
                                return;
                            }
                            saveBinderNativeDraft(`${selectedModelId}:${selectedModeId}`, nativeBinderDraft(params, jobName));
                            const saved = binderDraftRef.current ?? params.binder_workflow_draft;
                            const inherited = {
                                target_pdb: params.target_pdb ?? params.boltzgen_target_pdb_path ?? params.opendde_target_structure_path,
                                target_source: params.target_source,
                                selected_chain: params.target_chain ?? params.antigen_chain ?? params.target_chains ?? params.opendde_target_chains,
                                selected_residues: params.selected_residues,
                                target_model_number: params.target_model_number,
                                denovo_generator: engine,
                            };
                            const nextDraft = applyDeNovoGeneratorSelection(
                                { ...inherited, ...(saved && typeof saved === 'object' ? saved : {}) },
                                engine,
                            );
                            setBinderInitialDraft(nextDraft);
                            setClonedValues(nextDraft);
                            setWizardMode('templates');
                            setSelectedTemplateId('binder_design');
                            setEngineChooserOpen(false);
                        };
                        return (
                            <>
                                {nativeGenerationQuery.error && (
                                    <p role="status" className="text-sm text-amber-500">
                                        {nativeGenerationQuery.error.message} Catalog controls remain available; the native inventory may contain additional settings.
                                    </p>
                                )}
                                <NativeBinderGeneration
                                    key={`${selectedModelId}:${selectedModeId}`}
                                    model={selectedModelId as NativeBinderModel}
                                    mode={selectedModeId!}
                                    onSelectGenerator={handleSelectGenerator}
                                    onOpenNativeRoute={handleOpenNativeRoute}
                                    generationSlot={hasProteinBinderRound ? (
                                        <BinderRoundSettings
                                            values={params}
                                            onChange={(draft) => setParams((previous) => ({ ...previous, ...draft }))}
                                            selectedHotspots={extractRoundHotspots(params)}
                                            targetChains={extractRoundTargetChains(params)}
                                        />
                                    ) : undefined}
                                    parameters={visibleParams}
                                    values={params}
                                    profile={nativeGenerationInventory ? { profile: nativeGenerationInventory.profile, assets: nativeGenerationInventory.assets } : undefined}
                                    nativeBehavior={nativeGenerationInventory?.native_behavior}
                                    onBrowse={setShowFileBrowser}
                                    onPatch={(patch) => setParams((previous) => {
                                        const next = { ...previous, ...patch };
                                        for (const [k, v] of Object.entries(patch)) {
                                            if (v === undefined) delete next[k];
                                        }
                                        saveBinderNativeDraft(`${selectedModelId}:${selectedModeId}`, nativeBinderDraft(next, jobName));
                                        return next;
                                    })}
                                />
                            </>
                        );
                    })()}
                    {isCalibyNative && <CalibyNativeForm mode={selectedModeId!} parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                    {selectedModelId === 'protonpottsmpnn' && <ProtonPottsSettings parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                    {isLigandNative && <LigandMPNNDesignForm parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                    {selectedModelId === 'boltz_cp_experimental' && (
                        <aside className="text-xs text-slate-400">
                            <p>{foldCpTopologyMeaning}</p>
                            {(params.cp_topology ?? params.bcp_cp_topology) === '1d' && <p role="note" className="mt-2 text-amber-200">{foldCpConfidenceCaveat}</p>}
                        </aside>
                    )}

                    {!isNativeBinderGeneration && !isCalibyNative && !isLigandNative && selectedModelId !== 'protonpottsmpnn' && selectedMode && Object.keys(groupedParams).length > 0 && (
                        <div className="space-y-6 pt-6 border-t border-slate-700/50">
                            {['Inputs', 'General'].filter((g) => groupedParams[g]).map((groupName) => (
                                <div key={groupName}>
                                    {groupName !== 'General' && (
                                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                            <span className={`w-1 h-4 rounded-full ${groupName === 'Inputs' ? 'bg-emerald-500' : 'bg-blue-500'}`} />
                                            {groupName}
                                        </h3>
                                    )}
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                        {groupedParams[groupName].map((param: UntypedApiValue) => renderSequenceScalar(param))}
                                    </div>
                                </div>
                            ))}

                            {groupedParams['Advanced'] && (
                                <div className="border border-slate-700/50 rounded-lg overflow-hidden">
                                    <button
                                        type="button"
                                        onClick={() => setShowAdvanced(!showAdvanced)}
                                        className="w-full flex items-center justify-between px-4 py-3 bg-slate-800/50 hover:bg-slate-800/70 transition-colors"
                                    >
                                        <span className="text-sm font-medium text-slate-400 flex items-center gap-2">
                                            <span className="w-1 h-4 rounded-full bg-slate-500" />
                                            Advanced Settings
                                        </span>
                                        <span className="text-slate-500 text-xs">{showAdvanced ? '▲' : '▼'}</span>
                                    </button>
                                    {showAdvanced && (
                                        <div className="p-4 grid grid-cols-1 md:grid-cols-2 gap-4">
                                            {groupedParams['Advanced'].map((param: UntypedApiValue) => renderSequenceScalar(param))}
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    )}

                    {usesFampnn && (
                        <FampnnAnalysisControls
                            value={activeFampnnOverrides}
                            onChange={setFampnnOverrides}
                            summaryDefault="Declared input protein residues"
                            mutationDefault="Declared input protein residues"
                        />
                    )}
                    <GenericFrustratometerControl state={state} />

                    {selectedModeId === 'complex' && (
                        <div className="pt-6 border-t border-slate-700/50">
                            <LigandSelector
                                ligands={ligands}
                                setLigands={setLigands}
                                showCustomSmiles={true}
                            />
                        </div>
                    )}
                </div>
            </div>
        </section>
    );
}
