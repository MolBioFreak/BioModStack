import { ExecutionTargetPicker } from '../../ExecutionTargetPicker';
import { ModelDocumentationLinks } from '../../ModelDocumentationLinks';
import { InputPreviewSection, PreSubmitSummarySection } from './InputPreviewAndSummarySections';
import { RunRecordSection } from './RunRecordSection';
import { ScientificControlsSection } from './ScientificControlsSection';
import { SourceBrowserSection } from './SourceBrowserSection';
import type { ConformationalMappingLauncherProps } from './types';
import { useConformationalMappingController } from './useConformationalMappingController';

export function ConformationalMappingLauncher({
    onBack,
    initialValues,
    initialValuesSource,
    onDraftChange,
    services,
}: ConformationalMappingLauncherProps) {
    const controller = useConformationalMappingController({ initialValues, initialValuesSource, onDraftChange, services });

    return (
        <div className="w-full space-y-5 text-slate-200" data-bms-cm-launcher="canonical">
            <ExecutionTargetPicker
                workflowRequest={controller.effectivePayload ? { workflow_type: 'conformational_mapping', request: controller.effectivePayload } : null}
                requiredGpus={controller.form.backend === 'opendde_v2_ensemble' ? Math.max(1, controller.form.openddeCpSize || 1) : 1}
            />
            <header className="rounded-2xl border border-slate-700 bg-slate-900/80 p-4 sm:p-5">
                <div className="flex flex-wrap items-start justify-between gap-4">
                    <div>
                        <p className="text-xs font-semibold uppercase tracking-[0.18em] text-orange-300">Canonical operator launcher</p>
                        <h2 className="mt-1 text-2xl font-semibold text-white">Conformational Mapping</h2>
                        <p className="mt-2 max-w-5xl text-sm leading-6 text-slate-300">
                            Create structural hypotheses from immutable inputs. Review source identity, scientific settings, and expected output before admission.
                        </p>
                    </div>
                    {onBack && <button type="button" onClick={onBack} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300">Back</button>}
                </div>
                <div className="mt-4 grid gap-2 sm:grid-cols-2 xl:grid-cols-4" aria-label="Conformational Mapping workflow stages">
                    {[
                        ['1', 'Complete-complex Protenix v2 / OpenDDE v2 ensembles'],
                        ['2', 'Residue mapping'],
                        ['3', 'PyTorch Frustratometer landscapes'],
                        ['4', 'Support + ranking'],
                    ].map(([number, title]) => (
                        <div key={number} className="rounded-xl border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs">
                            <span className="mr-2 text-orange-300">{number}</span>{title}
                        </div>
                    ))}
                </div>
                <ModelDocumentationLinks
                    topics={['protenix', 'opendde', 'bioemu2', 'confornets', 'pytorch_frustratometer']}
                    summary="Protenix v2, OpenDDE v2, BioEmu2 ensemble generation, canonical ConforNets, and PyTorch Frustratometer analysis references."
                    compact
                    className="mt-4"
                />
            </header>

            <div className="grid items-start gap-5 xl:grid-cols-2" data-cm-launcher-columns>
                <div className="min-w-0 space-y-5 self-start" data-cm-launcher-column="record-source">
                    <RunRecordSection
                        form={controller.form}
                        update={controller.update}
                        backendLabel={controller.backendLabel}
                        expectedCount={controller.expectedCount}
                        selectedSource={controller.selectedSource}
                        availableChainIds={controller.availableChainIds}
                        validationErrors={controller.validationErrors}
                    />
                    <SourceBrowserSection controller={controller} />
                </div>
                <div className="min-w-0 space-y-5 self-start" data-cm-launcher-column="science-preview">
                    <ScientificControlsSection controller={controller} />
                    <InputPreviewSection controller={controller} />
                </div>
            </div>

            <PreSubmitSummarySection controller={controller} />
        </div>
    );
}

export default ConformationalMappingLauncher;
