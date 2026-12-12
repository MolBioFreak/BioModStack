import { EXECUTION_TARGET_STORAGE_KEY } from '../../lib/api';
import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { TemplateManagerModal } from '../../components/TemplateManagerModal';
import { resolveExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import { BindCraft2Settings } from '../../components/BindCraft2Settings';
import { BindCraft2Campaign } from '../../components/BindCraft2Campaign';
import { BinderRoundSettings, InitialInvocationSettings } from '../../components/BinderRoundSettings';
import { bc2DisplaySelectors, bc2SelectorSignature } from '../../lib/bc2LeafDisplay';
import { hydrateBinderRound } from '../../lib/binderRound';
import { BindCraft2StructureInputs } from '../../components/BindCraft2StructureInputs';
import { BinderGeneratorChooser } from '../../components/BinderGeneratorChooser';
import { previewBindCraft2Campaign } from '../../lib/bindcraft2AuthoringApi';
import { portableNativeSource } from '../../lib/nativeBinderAuthoring';
import { bc2SourceHandoff, initialRoundSteps } from '../../lib/binderShell';
import { binderShellError } from '../../lib/launchRecipeErrors';
import {
    hasLegacySavedBinderRound,
    hydrateInitialInvocationDraft,
    initialInvocationSteps,
    themedPanelStyle,
} from './helpers';
import type { ChainResidueIndexEntry } from '../../features/opendde/chemistry/OpenDDEBinderConstraintEditor';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

export function normalizeBc2HotspotTokens(
    targets: ReadonlyArray<Record<string, unknown>>,
    targetChainResidues?: readonly ChainResidueIndexEntry[],
): string[] {
    const chainIds = new Set((targetChainResidues ?? []).map((c) => c.id));
    const unambiguousCompactToCanonical = new Map<string, string>();
    const compactCounts = new Map<string, number>();
    for (const chain of targetChainResidues ?? []) {
        if (/^[0-9]/.test(chain.id)) continue;
        for (const res of chain.residues) {
            const iCode = (res.iCode || '').trim();
            const compact = `${chain.id}${res.resNum}${iCode}`;
            const canonical = `${chain.id}:${res.resNum}${iCode}`;
            compactCounts.set(compact, (compactCounts.get(compact) ?? 0) + 1);
            unambiguousCompactToCanonical.set(compact, canonical);
        }
    }
    for (const [compact, count] of compactCounts.entries()) {
        if (count > 1) unambiguousCompactToCanonical.delete(compact);
    }
    return targets.flatMap((t) => {
        const explicitChains = typeof t.chains === 'string' && t.chains.trim()
            ? t.chains.split(/[,; ]+/).map((c) => c.trim()).filter(Boolean)
            : [];
        const defaultChain = explicitChains[0] || '';
        if (typeof t.hotspots !== 'string' || !t.hotspots.trim()) return [];
        return t.hotspots.split(/[,; ]+/).map((tok) => tok.trim()).filter(Boolean).map((tok) => {
            if (tok.includes(':')) return tok;
            const mapped = unambiguousCompactToCanonical.get(tok);
            if (mapped) return mapped;
            if (defaultChain && /^-?[0-9]+[A-Za-z]?(?:[ ]*-[ ]*-?[0-9]+[A-Za-z]?)?$/.test(tok)) {
                return `${defaultChain}:${tok}`;
            }
            const compactSingle = /^([A-Za-z_][A-Za-z0-9_]*?)(-?[0-9]+)([A-Za-z]?)$/.exec(tok);
            if (compactSingle && (explicitChains.includes(compactSingle[1]) || chainIds.has(compactSingle[1]))) {
                return `${compactSingle[1]}:${compactSingle[2]}${compactSingle[3] || ''}`;
            }
            return tok;
        });
    });
}

interface BindCraft2WorkspacePanelProps {
    controller: AntibodyDenovoController;
}

export const BindCraft2WorkspacePanel = ({ controller }: BindCraft2WorkspacePanelProps) => {
    const {
        onBack, onOpenNativeRoute, onLoadTemplate, retainedDraft, setRetainedDraft,
        roundDraft, setRoundDraft, initialInvocationDraft, setInitialInvocationDraft,
        legacyBinderRoundMode, setLegacyBinderRoundMode, deNovoGenerator, selectDeNovoGenerator, authoringDraft,
        openNativeRoute, jobName, setJobName, showTemplateManager, setShowTemplateManager,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        bc2Settings, setBc2Settings, bc2Inventory, bc2Section, setBc2Section,
        bc2LaunchAvailable, bc2DiscoveryError, bc2SubmitError, setBc2SubmitError, bc2ErrorLocation,
        setBc2ErrorLocation, setBc2Preview, bc2PreviewBusy, setBc2PreviewBusy, previewAttempts,
        templateIntent, setTemplateIntent, incompatibleTemplate, setIncompatibleTemplate, keepLibraryOpen,
        pendingNativeRoute, setPendingNativeRoute, nativeScaffoldHandoff, setNativeScaffoldHandoff, requestedBc2Settings,
        currentBc2Request, activeBc2Preview, bc2InitialSources,
    } = controller.bc2;
    const { submitMutation, bc2CampaignRequest } = controller.submission;
    if (isRefinementMode || deNovoGenerator !== 'bindcraft2') return null;
    const bc2ActiveTargets = Array.isArray(bc2Settings.targets)
        ? (bc2Settings.targets as Array<Record<string, unknown>>).filter((t) => t && t.objective !== 'detarget')
        : [];
    const bc2TargetChainResidues = controller.target?.activeTargetModel?.chains?.length
        ? controller.target.activeTargetModel.chains
        : (controller.target?.parsedChains?.length ? controller.target.parsedChains : undefined);
    const bc2Hotspots = normalizeBc2HotspotTokens(bc2ActiveTargets, bc2TargetChainResidues);
    const bc2ExplicitTargetChains = [...new Set(bc2ActiveTargets.flatMap((t) =>
        typeof t.chains === 'string' && t.chains.trim()
            ? t.chains.split(/[,; ]+/).map((c) => c.trim()).filter(Boolean)
            : [],
    ))];
    const bc2TargetChains = bc2ExplicitTargetChains.length > 0
        ? bc2ExplicitTargetChains
        : (bc2TargetChainResidues?.map((c) => c.id) ?? []);
    return (
        <BindCraft2Campaign
            name={jobName} onNameChange={setJobName} onBack={onBack}
            generatorChooser={<BinderGeneratorChooser generator={deNovoGenerator} onSelect={selectDeNovoGenerator} onOpenNativeRoute={openNativeRoute} />}
            requestedSettings={requestedBc2Settings} preview={activeBc2Preview}
            inheritedSettings={bc2Inventory?.display && bc2SelectorSignature(bc2Inventory.display.selectors) === bc2SelectorSignature(bc2DisplaySelectors(bc2Settings, bc2Inventory)) ? bc2Inventory.display.values : undefined}
            inheritedOrigins={bc2Inventory?.display && bc2SelectorSignature(bc2Inventory.display.selectors) === bc2SelectorSignature(bc2DisplaySelectors(bc2Settings, bc2Inventory)) ? bc2Inventory.display.origins : undefined}
            roundSettings={
                <div hidden={bc2Section !== 'campaign'}>
                    <ol aria-label="Initial generation flow">
                        {(legacyBinderRoundMode
                            ? initialRoundSteps(deNovoGenerator, roundDraft.binder_round)
                            : initialInvocationSteps(deNovoGenerator, initialInvocationDraft)
                        ).map((step, index) => (
                            <li key={`${step.title}-${index}`}><strong>{step.title}</strong> — {step.detail}</li>
                        ))}
                    </ol>
                    {legacyBinderRoundMode ? (
                        <BinderRoundSettings
                            values={roundDraft}
                            onChange={setRoundDraft}
                            selectedHotspots={bc2Hotspots}
                            targetChains={bc2TargetChains.length > 0 ? bc2TargetChains : undefined}
                            targetChainResidues={bc2TargetChainResidues}
                        />
                    ) : (
                        <InitialInvocationSettings
                            draft={initialInvocationDraft}
                            onChange={(draft) => setInitialInvocationDraft(draft)}
                            selectedHotspots={bc2Hotspots}
                            targetChains={bc2TargetChains.length > 0 ? bc2TargetChains : undefined}
                            targetChainResidues={bc2TargetChainResidues}
                        />
                    )}
                </div>
            }
            section={bc2Section} onSectionChange={setBc2Section}
            previewBusy={bc2PreviewBusy} submitting={submitMutation.isPending}
            launchAvailable={bc2LaunchAvailable} error={bc2SubmitError}
            onPreview={async () => {
                setBc2SubmitError(null);
                setBc2PreviewBusy(true);
                const { identity, revision } = currentBc2Request.current;
                const attempt = previewAttempts.current.begin();
                const current = () => previewAttempts.current.isCurrent(attempt) && currentBc2Request.current.revision === revision && currentBc2Request.current.identity === identity;
                try {
                    const data = await previewBindCraft2Campaign(requestedBc2Settings);
                    if (current()) setBc2Preview({ identity, revision, data });
                } catch (error) {
                    if (current()) { const failure = binderShellError(error); setBc2ErrorLocation(failure); setBc2SubmitError(failure.message); }
                } finally { if (current()) setBc2PreviewBusy(false); }
            }}
            onLaunch={async () => {
                if (!activeBc2Preview) return;
                setBc2SubmitError(null);
                try { await submitMutation.mutateAsync({ ...bc2CampaignRequest,
                    params: { ...bc2CampaignRequest.params, bc2_preview_digest: activeBc2Preview.preview_digest } }); }
                catch (error) {
                    const failed = error as { response?: { data?: { detail?: unknown } }; message?: string };
                    const detail = failed.response?.data?.detail;
                    setBc2SubmitError(typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : failed.message ?? 'Campaign submission failed');
                }
            }}
            onOpenLibrary={() => { setTemplateIntent('browse'); setShowTemplateManager(true); }}
            onSaveCampaign={() => { setTemplateIntent('save'); setShowTemplateManager(true); }}
            executionTarget={<ExecutionTargetPicker workflowRequest={bc2CampaignRequest} />}
            library={<><TemplateManagerModal isOpen={showTemplateManager} onClose={() => { if (keepLibraryOpen.current) { keepLibraryOpen.current = false; return; } setShowTemplateManager(false); setIncompatibleTemplate(null); }}
                onSelect={template => {
                    const params = template.params || {};
                    if (resolveExistingDeNovoGenerator({ ...params, model_id: template.model_id, mode: template.mode }) !== 'bindcraft2') {
                        keepLibraryOpen.current = true;
                        setIncompatibleTemplate(template);
                        return;
                    }
                    if (onLoadTemplate) { onLoadTemplate(template); return; }
                    setRetainedDraft(params);
                    setRoundDraft(hydrateBinderRound(params));
                    setInitialInvocationDraft(hydrateInitialInvocationDraft(params));
                    setLegacyBinderRoundMode(hasLegacySavedBinderRound(params));
                    setJobName(params.job_name ?? template.name);
                    setBc2Settings(params.bindcraft2_settings && typeof params.bindcraft2_settings === 'object' && !Array.isArray(params.bindcraft2_settings)
                        ? params.bindcraft2_settings : {});
                }}
                currentParams={templateIntent === 'save' ? { ...authoringDraft, execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null, job_name: jobName, denovo_generator: 'bindcraft2', bindcraft2_settings: requestedBc2Settings } : undefined}
                currentModelId="bindcraft2" currentMode="campaign" baseTemplateId="binder_design" initialIntent={templateIntent} />
                {showTemplateManager && incompatibleTemplate && <div role="alert" className="fixed bottom-4 left-4 right-4 z-[60] rounded-xl border bg-[var(--bg-secondary)] p-4">
                    <p>{incompatibleTemplate.name} belongs to another workflow. The current campaign is unchanged.</p>
                    {onLoadTemplate && <button type="button" onClick={() => onLoadTemplate(incompatibleTemplate)}>Load in its own workflow</button>}
                    <button type="button" onClick={() => setIncompatibleTemplate(null)}>Continue browsing</button>
                </div>}</>}
        >
            {pendingNativeRoute && <section aria-label="Choose destination sources" className="space-y-3 rounded-xl border p-4" style={themedPanelStyle}>
                <h3>Choose sources for the destination engine</h3>
                <p>The full BindCraft2 source context will be retained. Destination settings, including explicit clears, take precedence. Chains and hotspots must be chosen in the destination's native controls.</p>
                {Boolean(bc2Settings.binder_scaffold) && <label className="block"><input type="checkbox" checked={nativeScaffoldHandoff} onChange={event => setNativeScaffoldHandoff(event.target.checked)} /> Also reuse the BC2 scaffold where compatible</label>}
                {(Array.isArray(bc2Settings.targets) ? bc2Settings.targets : []).map((target, index) => <button type="button" key={index} onClick={() => {
                    const references = retainedDraft.bc2_source_references ?? {};
                    const selected = bc2SourceHandoff({ ...bc2Settings, targets: [target] }, { ...references, 'target:0': references[`target:${index}`] });
                    const full = bc2SourceHandoff(bc2Settings, references);
                    const sources: ReturnType<typeof bc2SourceHandoff> = { ...selected, framework: nativeScaffoldHandoff ? selected.framework : undefined, bc2: full.bc2 };
                    onOpenNativeRoute?.({ ...pendingNativeRoute, sources }); setPendingNativeRoute(null);
                }}>Use BC2 target {index + 1}: {target.name || target.target_path || 'native source'}</button>)}
                <button type="button" onClick={() => { const full = bc2SourceHandoff(bc2Settings, retainedDraft.bc2_source_references); const sources: ReturnType<typeof bc2SourceHandoff> = { bc2: full.bc2 }; onOpenNativeRoute?.({ ...pendingNativeRoute, sources }); setPendingNativeRoute(null); }}>Continue with destination sources</button>
                <button type="button" onClick={() => setPendingNativeRoute(null)}>Cancel engine handoff</button>
            </section>}
            {bc2SubmitError && <button type="button" onClick={() => {
                const failure = bc2ErrorLocation ?? binderShellError({ message: bc2SubmitError });
                setBc2Section(failure.section);
                requestAnimationFrame(() => {
                    const card = [...document.querySelectorAll<HTMLElement>('[data-bc2-field]')].find(node => node.dataset.bc2Field === failure.field);
                    for (let node: HTMLElement | null = card ?? null; node; node = node.parentElement) if (node instanceof HTMLDetailsElement) node.open = true;
                    card?.scrollIntoView?.({ block: 'nearest' }); card?.querySelector<HTMLElement>('input,select,button')?.focus();
                });
            }}>Open {bc2ErrorLocation?.field ?? binderShellError({ message: bc2SubmitError }).field ?? 'campaign'} settings</button>}
            {bc2DiscoveryError && bc2Inventory && <p role="status" className="text-sm text-[var(--text-secondary)]">{bc2DiscoveryError} Explicit settings and launch behavior are unchanged.</p>}
            {bc2Inventory ? <BindCraft2Settings inventory={bc2Inventory} value={bc2Settings} onChange={setBc2Settings} launchAvailable={bc2LaunchAvailable} section={bc2Section}
                {...{ effectiveSettings: activeBc2Preview?.effective_settings }}
                structureInputs={<BindCraft2StructureInputs value={bc2Settings} onChange={setBc2Settings} inventory={bc2Inventory} initialSources={bc2InitialSources} sourceReferences={retainedDraft.bc2_source_references}
                    onSourcePrepared={entry => setRetainedDraft(previous => ({ ...previous, bc2_source_references: { ...(previous.bc2_source_references || {}), [entry.role === 'target' ? `target:${entry.targetIndex}` : 'scaffold']: { path: entry.path, source: portableNativeSource(entry.source) } } }))} />} />
                : <div className="rounded-xl border p-6" style={themedPanelStyle}><p role={bc2DiscoveryError ? 'alert' : 'status'}>{bc2DiscoveryError ?? 'Loading BindCraft2 settings…'}</p></div>}
        </BindCraft2Campaign>
    );
};
