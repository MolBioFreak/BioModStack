import FrustratometerSettingsPanel from '../../components/frustratometer/FrustratometerSettingsPanel';
import { isDedicatedLauncherTemplate } from '../../components/jobSubmissionTemplateState.js';
import { LigandSelector } from '../../components/LigandSelector';
import { ModelDocumentationLinks } from '../../components/ModelDocumentationLinks';
import { ModelIntegrationControl } from '../../components/ModelIntegrationControl';
import { compactUiCopy, ParamField } from '../../components/ModelParameterField';
import { getTemplateDocumentationTopics } from './jobSubmissionHelpers';
import type { JobSubmissionState } from './useJobSubmissionState';

interface GenericFrustratometerControlProps {
    state: JobSubmissionState;
}

export function GenericFrustratometerControl({ state }: GenericFrustratometerControlProps) {
    const {
        resolvedFrustratometerWorkflowId,
        configuredFrustratometerWorkflow,
        runFrustratometer,
        setExplicitRunFrustratometer,
        setParams,
        frustratometerIntegrationQuery,
        frustratometerSettings,
        setFrustratometerSettings,
    } = state;

    if (!resolvedFrustratometerWorkflowId) return null;

    return (
        <div
            className="rounded-xl border border-cyan-900/70 bg-cyan-950/15 p-4"
            data-job-submission-frustratometer
        >
            {configuredFrustratometerWorkflow ? (
                <ModelIntegrationControl
                    modelId="pytorch_frustratometer"
                    workflowId={resolvedFrustratometerWorkflowId}
                    checked={runFrustratometer}
                    onChange={(checked) => {
                        setExplicitRunFrustratometer(checked);
                        setParams((previous) => ({ ...previous, run_frustratometer: checked }));
                    }}
                    fallbackLabel="Frustration analysis"
                    integration={frustratometerIntegrationQuery.data}
                    settingsControl={(
                        <FrustratometerSettingsPanel
                            value={frustratometerSettings}
                            onChange={(settings) => {
                                setFrustratometerSettings(settings);
                                setParams((previous) => ({ ...previous, frustratometer_settings: settings }));
                            }}
                            compact
                        />
                    )}
                />
            ) : (
                <p role="alert" className="text-sm text-amber-300">
                    PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.
                </p>
            )}
        </div>
    );
}

interface GenericTemplateConfigSectionProps {
    state: JobSubmissionState;
}

export function GenericTemplateConfigSection({ state }: GenericTemplateConfigSectionProps) {
    const {
        selectedTemplateId,
        templateDetail,
        handleDedicatedTemplateBack,
        params,
        groupedTemplateParams,
        showAdvanced,
        setShowAdvanced,
        updateParam,
        setShowFileBrowser,
        setActiveSequenceField,
        setShowSequenceManager,
        setSequenceToSave,
        ligandPresets,
        unsupportedFampnnParent,
        fampnnError,
        ligands,
        setLigands,
    } = state;

    if (!selectedTemplateId || isDedicatedLauncherTemplate(selectedTemplateId) || !templateDetail) {
        return null;
    }

    return (
        <section className="animate-in fade-in slide-in-from-bottom-4 duration-500" data-bms-template-config-shell="true">
            <div className="rounded-2xl border border-slate-700 bg-slate-900/45 p-6 shadow-xl">
                <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
                    <div>
                        <button
                            type="button"
                            onClick={handleDedicatedTemplateBack}
                            className="mb-3 inline-flex items-center rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 transition-colors hover:bg-slate-800 hover:text-white"
                        >
                            ← Back to workflows
                        </button>
                        <h2 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
                            <span className={`h-6 w-1.5 rounded-full ${templateDetail.experimental ? 'bg-orange-400' : 'bg-emerald-500'}`} />
                            {templateDetail.name}
                            {templateDetail.experimental && (
                                <span className="rounded-full border border-orange-400/25 bg-orange-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-orange-300">
                                    Experimental Alpha
                                </span>
                            )}
                        </h2>
                        <p className="mt-1 max-w-3xl text-sm text-slate-400">
                            {compactUiCopy(templateDetail.description || templateDetail.goal || '', 170)}
                        </p>
                    </div>
                    <ModelDocumentationLinks
                        topics={getTemplateDocumentationTopics(templateDetail, params)}
                        summary="Model docs update from the selected workflow model; launch controls stay here."
                        compact
                        className="min-w-[18rem] flex-1 md:max-w-xl"
                    />
                </div>

                <div className="mb-6 flex flex-wrap items-center gap-2 border-y border-slate-800 py-3 text-[11px]">
                    {templateDetail.stages.map((stage: UntypedApiValue, idx: number) => (
                        <div key={idx} className="flex items-center gap-2">
                            <span className="rounded-md bg-slate-800 px-2 py-1 font-medium text-slate-300">
                                {stage.tool}
                            </span>
                            {idx < templateDetail.stages.length - 1 && (
                                <span className="text-slate-600">→</span>
                            )}
                        </div>
                    ))}
                </div>

                <div className="space-y-6">
                    {['Inputs', 'Mapping Mode', 'Model Orchestration', 'Outputs', 'Advanced'].filter((group) => groupedTemplateParams[group]).map((groupName) => (
                        <div key={groupName} className={groupName === 'Advanced' ? 'rounded-xl border border-slate-700/60' : ''}>
                            {groupName === 'Advanced' ? (
                                <button
                                    type="button"
                                    onClick={() => setShowAdvanced(!showAdvanced)}
                                    className="flex w-full items-center justify-between rounded-xl bg-slate-800/45 px-4 py-3 text-left transition-colors hover:bg-slate-800/70"
                                >
                                    <span className="flex items-center gap-2 text-sm font-medium text-slate-300">
                                        <span className="h-4 w-1 rounded-full bg-slate-500" />
                                        Advanced / Runtime Paths
                                    </span>
                                    <span className="text-xs text-slate-500">{showAdvanced ? '▲' : '▼'}</span>
                                </button>
                            ) : (
                                <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-300">
                                    <span className={`h-4 w-1 rounded-full ${groupName === 'Inputs' ? 'bg-emerald-500' : groupName === 'Outputs' ? 'bg-purple-500' : 'bg-blue-500'}`} />
                                    {groupName}
                                </h3>
                            )}
                            {(groupName !== 'Advanced' || showAdvanced) && (
                                <div className={`${groupName === 'Advanced' ? 'p-4 ' : ''}grid grid-cols-1 gap-4 md:grid-cols-2`}>
                                    {groupedTemplateParams[groupName].map((param: UntypedApiValue) => (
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
                                    ))}
                                </div>
                            )}
                        </div>
                    ))}
                </div>

                {unsupportedFampnnParent && <p role="alert">{fampnnError}</p>}
                <GenericFrustratometerControl state={state} />

                {(templateDetail?.preset_params?.pred_method
                    || selectedTemplateId?.includes('structure')
                    || selectedTemplateId?.includes('predict')) && (
                    <LigandSelector
                        ligands={ligands}
                        setLigands={setLigands}
                        showCustomSmiles={true}
                    />
                )}
            </div>
        </section>
    );
}
