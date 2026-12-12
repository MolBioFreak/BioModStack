import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { candidateKey, readRoundStorage } from '../lib/binderSelectedRound';
import { BinderNextRound, type NativeRoundEditorProps } from './BinderNextRound';
import { useQueries } from '@tanstack/react-query';
import { isAxiosError } from 'axios';
import { downloadDesignPdb, fetchDesignById, fetchJobById, fetchModelById, fetchFiles } from '../lib/api';
import { fetchDiagnosticSelectionContext, type CandidateDocuments, type DiagnosticSelectionContext } from '../lib/binderDiagnosticSelection';
import { submitBinderSelected, readBinderCandidateDocuments, writeBinderCandidateDocuments, type BinderOperation, type NativeCandidateSource } from '../lib/binderContinuation';
import { BinderWorkflowWorkspace } from './BinderWorkflowWorkspace';
import { SequenceManager } from './SequenceManager';
import { StructuralSourceFiles } from './StructuralSourceFiles';
import EpitopeMolstarViewer from './EpitopeMolstarViewer';
import { CDRRangeSelector, type CDRDefinition } from './CDRRangeSelector';
import {
    EpitopeSelector,
    buildUnambiguousCompactKeySet,
    canonicalResidueKey,
    compactResidueKey,
    isResidueSelected,
} from './EpitopeSelector';
import type { Chain } from '../utils/pdbUtils';
import { parseBC2Document, type BC2Document } from '../lib/bindcraft2StructureInputs';
import { BindCraft2SettingsReadback } from './BindCraft2NativeResults';
import { blindFixedParameters, roundParameterIsBound } from '../lib/binderRound';
import { declaredBinderRoleDefaults, type DeclaredDocumentRoles } from '../lib/binderSourceRoles';
import { nativeParameterDisplay } from '../lib/nativeBinderAuthoring';
import { ParamField } from './ModelParameterField';
import { invocationSettingsFields } from '../lib/invocationSettingsFields';
import { InvocationNativeSettings } from './InvocationNativeSettings';
import { SequenceDesignerSettings } from './SequenceDesignerSettings';
const ProtonPottsSettings = lazy(() => import('./ProtonPottsSettings').then(module => ({ default: module.ProtonPottsSettings })));
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { FrustratometerSettingsPanel } from './frustratometer/FrustratometerSettingsPanel';
import { hydrateFrustratometerSettings } from '../lib/frustratometerApi';
import { OpenDDEBinderConstraintEditor, type OpenDDEBinderConstraintValue } from '../features/opendde/chemistry/OpenDDEBinderConstraintEditor';

const OPENDDE_CONSTRAINT_KEYS = new Set(['distance_constraint', 'constraint', 'opendde_use_tfg_guidance', 'opendde_tfg_rigid']);

const parseSelectedRoleChains = (raw: unknown): string[] => {
    if (Array.isArray(raw)) {
        return [...new Set(raw.map(item => String(item ?? '').trim()).filter(Boolean))];
    }
    if (typeof raw === 'string' && raw.trim()) {
        return [...new Set(raw.split(/[,; ]+/).map(item => item.trim()).filter(Boolean))];
    }
    return [];
};

const declaredChainsFromRoleDocuments = (
    documents: ReadonlyArray<DeclaredDocumentRoles | undefined>,
    role: 'binder_chains' | 'target_chains',
): string[] => {
    const present = documents
        .map(doc => parseSelectedRoleChains(doc?.[role]))
        .filter(list => list.length > 0);
    if (present.length === 0) return [];
    return present[0];
};

export function resolveSelectedOpenDDEEntityLayout(input: {
    params: Record<string, UntypedApiValue>;
    roleDocuments: ReadonlyArray<DeclaredDocumentRoles | undefined>;
    inspectedChains?: readonly Chain[];
}): {
    binderChains: string[];
    targetChains: string[];
    binderEntityIndices: number[];
    targetEntityIndex: number;
    targetChainResidues?: Chain[];
} {
    const inspectedChains = input.inspectedChains ?? [];
    const inspectedIds = inspectedChains.map(chain => chain.id);
    let binderChains = parseSelectedRoleChains(input.params.binder_chains ?? input.params.design_chain);
    if (binderChains.length === 0) {
        binderChains = declaredChainsFromRoleDocuments(input.roleDocuments, 'binder_chains');
    }
    let targetChains = parseSelectedRoleChains(input.params.target_chains ?? input.params.target_chain);
    if (targetChains.length === 0) {
        targetChains = declaredChainsFromRoleDocuments(input.roleDocuments, 'target_chains');
    }
    if (binderChains.length > 0 && targetChains.length === 0 && inspectedIds.length > 0) {
        const binderSet = new Set(binderChains);
        targetChains = inspectedIds.filter(id => !binderSet.has(id));
    } else if (targetChains.length > 0 && binderChains.length === 0 && inspectedIds.length > 0) {
        const targetSet = new Set(targetChains);
        binderChains = inspectedIds.filter(id => !targetSet.has(id));
    }
    const binderCount = Math.max(1, binderChains.length);
    const binderEntityIndices = Array.from({ length: binderCount }, (_, idx) => idx + 1);
    const targetEntityIndex = binderEntityIndices.length + 1;
    const matchedTargetResidues = inspectedChains.length > 0 && targetChains.length > 0
        ? targetChains
            .map(id => inspectedChains.find(chain => chain.id === id))
            .filter((chain): chain is Chain => Boolean(chain))
        : [];
    const targetChainResidues = matchedTargetResidues.length > 0
        ? matchedTargetResidues
        : (inspectedChains.length > 0 ? [...inspectedChains] : undefined);
    return {
        binderChains,
        targetChains,
        binderEntityIndices,
        targetEntityIndex,
        targetChainResidues,
    };
}

const models = { refine: 'binder_refinement', caliby: 'caliby_binder', fampnn: 'fampnn', proteinmpnn: 'proteinmpnn', protonpottsmpnn: 'protonpottsmpnn', predict_boltz2: 'boltz2', predict_protenix: 'protenix', predict_opendde: 'opendde', predict_esmfold2: 'esmfold2' } as const;
const modes = { refine: 'refine', caliby: 'design', fampnn: 'binder_design', proteinmpnn: 'design', protonpottsmpnn: 'redesign', predict_boltz2: 'complex', predict_protenix: 'complex', predict_opendde: 'complex', predict_esmfold2: 'predict' } as const;
const roleFields = new Set(['binder_chains', 'design_chain', 'target_chains', 'target_chain']);
const systemInputs = new Set(['pdb_paths', 'source_identity_json', 'selected_input_dir', 'selected_input_manifest', 'input_pdb', 'sequence', 'sequence_name']);
const modelFields = (model: UntypedApiValue, operation: Exclude<BinderOperation, 'pytorch_frustratometer'>, mode?: string) => {
    if (mode !== undefined) return invocationSettingsFields({ ...model, params: model?.params ?? [] }, mode)
        .filter((p: UntypedApiValue) => !p.hidden && !systemInputs.has(p.name));
    const legacy = model?.modes?.find((item: UntypedApiValue) => item.id === modes[operation]);
    return (model?.params ?? []).filter((p: UntypedApiValue) => !p.hidden && !systemInputs.has(p.name)
        && !(operation === 'protonpottsmpnn' && p.name === 'target_pdb')
        && (!legacy?.params?.length || legacy.params.includes(p.name)));
};
export interface BinderSelectedControlsProps {
    sourceJobId: string;
    /** Only newly added suite stages use whole composition; saved binder drafts are unchanged. */
    operationScope?: 'binder' | 'whole_composition';
    projectDraftRef?: import('../lib/binderSelectedRound').ProjectRoundDraftRef;
    selectedDesignIds: string[];
    selectedNativeSources?: NativeCandidateSource[];
    onOpenJob: (id: string) => void;
    candidateDocuments?: CandidateDocuments;
    launchContextId?: string | null;
    inspectDesignId?: string;
    editor?: NativeRoundEditorProps;
    onLegacyFullLoop?: () => void;
    onClearSelection?: () => void;
}

/** Reuse global model parameter metadata and native PyTorch Frustratometer settings. */
export function BinderOperationEditor({ sourceJobId, selectedDesignIds, selectedNativeSources = [], onOpenJob, candidateDocuments, launchContextId, inspectDesignId, editor }: BinderSelectedControlsProps) {
    const editorRef = useRef(editor);
    editorRef.current = editor;
    const [section, setSection] = useState(editor ? 'settings' : 'sources');
    const [inspectId, setInspectId] = useState<string | null>(inspectDesignId ?? null);
    useEffect(() => { if (inspectDesignId) { setInspectId(inspectDesignId); setSection('sources'); } }, [inspectDesignId]);
    const [inspectionDocument, setInspectionDocument] = useState<BC2Document | null>(null);
    const [inspectionModel, setInspectionModel] = useState<number | null>(null);
    const [cdrChain, setCdrChain] = useState('');
    const [inspectionResidues, setInspectionResidues] = useState<Set<string>>(new Set());
    const [fileField, setFileField] = useState<string | null>(null);
    const [fileFolder, setFileFolder] = useState('/');
    const [fileEntries, setFileEntries] = useState<Array<{ path: string; name: string; is_directory: boolean }>>([]);
    const [sequenceField, setSequenceField] = useState('');
    const [showSequences, setShowSequences] = useState(false);
    const [documentSelections, setDocumentSelections] = useState<CandidateDocuments>(() => candidateDocuments ?? readBinderCandidateDocuments(sourceJobId));
    const [sourceRows, setSourceRows] = useState<Record<string, { owner: string; documents: DiagnosticSelectionContext['candidate_documents'][string] }>>({});
    const [sourceError, setSourceError] = useState<string | null>(null);
    const selectedKey = JSON.stringify(selectedDesignIds);
    const documentKey = JSON.stringify(candidateDocuments);
    useEffect(() => { setDocumentSelections(documentKey ? JSON.parse(documentKey) : readBinderCandidateDocuments(sourceJobId)); }, [sourceJobId, documentKey]);
    useEffect(() => {
        const sync = (event: Event) => { const detail = (event as CustomEvent).detail; if (detail.jobId === sourceJobId) setDocumentSelections(detail.documents); };
        window.addEventListener('bms:binder-documents', sync);
        return () => window.removeEventListener('bms:binder-documents', sync);
    }, [sourceJobId]);
    const chooseDocument = (id: string, value: string) => {
        const next = { ...documentSelections };
        const selector = JSON.parse(value);
        if (Object.keys(selector).length) next[id] = selector;
        else delete next[id];
        writeBinderCandidateDocuments(sourceJobId, next);
        setDocumentSelections(next);
    };
    useEffect(() => {
        let current = true;
        setSourceRows({}); setSourceError(null);
        const contexts = new Map<string, ReturnType<typeof fetchDiagnosticSelectionContext>>();
        void Promise.all((JSON.parse(selectedKey) as string[]).map(async id => {
            const { data } = await fetchDesignById(id);
            const owner = data.job_id;
            if (!owner) return [id, { owner: sourceJobId, documents: [] }] as const;
            if (!contexts.has(owner)) contexts.set(owner, fetchDiagnosticSelectionContext(owner));
            const context = await contexts.get(owner)!;
            return [id, { owner, documents: context.candidate_documents?.[id] ?? [] }] as const;
        })).then(rows => { if (current) setSourceRows(Object.fromEntries(rows)); })
            .catch(reason => { if (current) setSourceError(String(reason)); });
        return () => { current = false; };
    }, [sourceJobId, selectedKey]);
    const [legacyOperation, setOperation] = useState<BinderOperation>('refine');
    const operation = editor?.operation ?? legacyOperation;
    const touchedRoles = useRef<Record<string, Set<string>>>({ [operation]: new Set(Object.keys(editor?.params ?? {})) });
    const [model, setModel] = useState<UntypedApiValue | null>(null);
    const [settings, setSettings] = useState<Record<string, Record<string, UntypedApiValue>>>({});
    const [frustra, setFrustra] = useState(() => hydrateFrustratometerSettings(undefined));
    const [inspectionError, setInspectionError] = useState<string | null>(null);
    const nativeSourceKey = (source: NativeCandidateSource) => JSON.stringify([source.job_id, source.artifact_id]);
    const firstSelectedId = inspectId ?? selectedDesignIds[0] ?? (selectedNativeSources[0] && nativeSourceKey(selectedNativeSources[0]));
    const inspectedNative = selectedNativeSources.find(source => nativeSourceKey(source) === firstSelectedId);
    const selectedCount = selectedDesignIds.length + selectedNativeSources.length;
    const inspectedDocument = documentSelections[firstSelectedId];
    const inspectedRow = sourceRows[firstSelectedId];
    useEffect(() => {
        const controller = new AbortController();
        setInspectionDocument(null); setInspectionModel(null); setCdrChain(''); setInspectionResidues(new Set()); setInspectionError(null);
        if ((!inspectId && operation !== 'pytorch_frustratometer') || !firstSelectedId) return;
        void (async () => {
            const data = inspectedNative ? null : (await fetchDesignById(firstSelectedId)).data;
            const explicit = inspectedDocument && (inspectedDocument.artifact_id !== undefined || inspectedDocument.target_state !== undefined);
            const matches = inspectedRow?.documents.filter(doc => (!inspectedDocument?.artifact_id || doc.artifact_id === inspectedDocument.artifact_id)
                && (inspectedDocument?.target_state === undefined || doc.target_state === inspectedDocument.target_state)) ?? [];
            const document = matches.length === 1 ? matches[0] as typeof matches[number] & { download_url?: string } : undefined;
            if (explicit && !document?.download_url) throw new Error('Selected document inspection is not available yet');
            if (inspectedNative && (!inspectedNative.document?.download_url || inspectedNative.document.artifact_id !== inspectedNative.artifact_id)) throw new Error('Exact saved native document inspection is unavailable. No primary is substituted.');
            const url = inspectedNative ? inspectedNative.document!.download_url! : explicit ? document!.download_url! : downloadDesignPdb(firstSelectedId);
            const response = await fetch(url, { credentials: 'same-origin', signal: controller.signal });
            if (!response.ok) throw new Error(`Selected source inspection failed (${response.status})`);
            const bytes = await response.arrayBuffer();
            const suffix = /\.(cif|mmcif)$/i.test(inspectedNative ? inspectedNative.document?.logical_path ?? '' : explicit ? matches[0]?.logical_path ?? '' : data?.pdb_path ?? '') ? '.cif' : '.pdb';
            const file = new File([bytes], `${firstSelectedId}${suffix}`);
            const parsed = await parseBC2Document(new TextDecoder().decode(bytes), file.name);
            if (!controller.signal.aborted) setInspectionDocument(parsed);
        })().catch(reason => { if (!controller.signal.aborted) setInspectionError(String(reason)); });
        return () => controller.abort();
    }, [operation, inspectId, firstSelectedId, sourceJobId, inspectedDocument, inspectedRow, inspectedNative]);
    const [target, setTarget] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [children, setChildren] = useState<Array<{ id: string; name: string }>>([]);
    const childQueries = useQueries({ queries: children.map(child => ({
        queryKey: ['binder-child-job', child.id], queryFn: () => fetchJobById(child.id).then(response => response.data),
        refetchInterval: (query: { state: { data?: { status?: string } } }) => !query.state.data?.status || ['queued', 'running'].includes(query.state.data.status) ? 3000 : false,
    })) });
    useEffect(() => {
        let current = true;
        setModel(null);
        setError(null);
        if (operation === 'pytorch_frustratometer') return;
        fetchModelById(models[operation]).then(({ data }) => {
            if (!current) return;
            setModel(data);
            const defaults = Object.fromEntries(modelFields(data, operation, editorRef.current?.mode)
                .filter((p: UntypedApiValue) => p.display_applicable !== false && p.default !== undefined && !roleFields.has(p.name) && !(p.defaults_by_task && p.default === null))
                .map((p: UntypedApiValue) => [p.name, editorRef.current && operation.startsWith('predict_') && blindFixedParameters.has(p.name) ? false : p.default]));
            if (!editorRef.current) setSettings(previous => ({ ...previous, [operation]: { ...defaults, ...previous[operation] } }));
        }).catch(reason => { if (current) setError(String(reason)); });
        return () => { current = false; };
    }, [operation, editor?.mode]);
    const params = editor?.params ?? settings[operation] ?? {};
    const updateParam = (key: string, value: UntypedApiValue) => {
        (touchedRoles.current[operation] ??= new Set()).add(key);
        if (editor) editor.onChange({ ...params, [key]: value });
        else setSettings(previous => ({ ...previous, [operation]: { ...previous[operation], [key]: value } }));
    };
    const updateOpenDDEConstraints = (patch: Partial<OpenDDEBinderConstraintValue>) => {
        const next: Record<string, UntypedApiValue> = { ...params };
        for (const [key, value] of Object.entries(patch)) {
            (touchedRoles.current[operation] ??= new Set()).add(key);
            if (value === undefined) delete next[key];
            else next[key] = value;
        }
        if (editor) editor.onChange(next);
        else setSettings(previous => ({ ...previous, [operation]: next }));
    };
    const roleDocuments = [
        ...selectedDesignIds.map(id => {
            const selector = documentSelections[id];
            const inventory = sourceRows[id]?.documents ?? [];
            const exact = selector ? inventory.filter(doc => (!selector.artifact_id || doc.artifact_id === selector.artifact_id) && (selector.target_state === undefined || doc.target_state === selector.target_state)) : inventory.filter(doc => doc.primary);
            const document = exact.length === 1 ? exact[0] : !selector && inventory.length === 1 ? inventory[0] : undefined;
            return document as DeclaredDocumentRoles | undefined;
        }),
        ...selectedNativeSources.map(source => source.document as DeclaredDocumentRoles | undefined),
    ];
    const declaredRoleKey = JSON.stringify(operation === 'pytorch_frustratometer' ? {} : declaredBinderRoleDefaults(roleDocuments, modelFields(model, operation, editor?.mode)));
    useEffect(() => {
        const declared = JSON.parse(declaredRoleKey) as Record<string, string | string[]>;
        const current = editorRef.current?.params ?? settings[operation] ?? {};
        const updates = Object.fromEntries(Object.entries(declared).filter(([key, value]) => !touchedRoles.current[operation]?.has(key) && JSON.stringify(current[key]) !== JSON.stringify(value)));
        if (!Object.keys(updates).length) return;
        if (editorRef.current) editorRef.current.onChange({ ...current, ...updates });
        else setSettings(previous => ({ ...previous, [operation]: { ...previous[operation], ...updates } }));
    }, [declaredRoleKey, operation]);
    const displayParameter = (param: UntypedApiValue) => (roleFields.has(param.name) && !Object.hasOwn(params, param.name)) || (Object.hasOwn(params, param.name) && params[param.name] === null)
        ? { ...param, default: undefined }
        : param.defaults_by_task && params.ppiflow_task && !Object.hasOwn(params, param.name)
            ? { ...param, default: param.defaults_by_task[params.ppiflow_task] ?? param.default } : param;
    const browseFiles = async (path: string) => {
        try { const { data } = await fetchFiles(path); setFileFolder(path); setFileEntries(data.entries); }
        catch (reason) { setError(String(reason)); }
    };
    const fields = operation === 'pytorch_frustratometer' ? [] : modelFields(model, operation, editor?.mode).filter((field: UntypedApiValue) => !(operation === 'predict_opendde' && OPENDDE_CONSTRAINT_KEYS.has(field.name)) && (editor || nativeParameterDisplay(field, params).applicable) && (!editor || !(roundParameterIsBound(field.name) || field.name === 'target_pdb') || ['binder_chains', 'target_chains', 'design_chain', 'target_chain'].includes(field.name)));
    const inspectedModel = inspectionDocument?.models.find(model => model.number === inspectionModel) ?? (inspectionDocument?.models.length === 1 ? inspectionDocument.models[0] : undefined);
    const inspectedChains = inspectedModel?.chains ?? [];
    const inspectedUnambiguousCompactKeys = buildUnambiguousCompactKeySet(inspectedChains);
    const inspectedRoleDoc: DeclaredDocumentRoles | undefined = inspectedNative
        ? (inspectedNative.document as DeclaredDocumentRoles | undefined)
        : (() => {
            const inv = inspectedRow?.documents ?? [];
            const exact = inspectedDocument
                ? inv.filter(doc => (!inspectedDocument.artifact_id || doc.artifact_id === inspectedDocument.artifact_id)
                    && (inspectedDocument.target_state === undefined || doc.target_state === inspectedDocument.target_state))
                : inv.filter(doc => doc.primary);
            const doc = exact.length === 1 ? exact[0] : !inspectedDocument && inv.length === 1 ? inv[0] : undefined;
            return doc as DeclaredDocumentRoles | undefined;
        })();
    const openddeEntityLayout = resolveSelectedOpenDDEEntityLayout({
        params,
        roleDocuments: inspectedRoleDoc ? [inspectedRoleDoc, ...roleDocuments] : roleDocuments,
        inspectedChains,
    });
    const toggleInspectedResidue = (residueKey: string) => {
        const matched = inspectedChains
            .flatMap(chain => chain.residues.map(residue => ({ chainId: residue.chainId || chain.id, residue })))
            .find(({ chainId, residue }) => {
                const canon = canonicalResidueKey(residue, chainId);
                const compact = compactResidueKey(residue, chainId);
                return canon === residueKey || (inspectedUnambiguousCompactKeys.has(compact) && compact === residueKey);
            });
        setInspectionResidues(current => {
            const next = new Set(current);
            if (!matched) {
                if (next.has(residueKey)) next.delete(residueKey);
                else next.add(residueKey);
                return next;
            }
            const canon = canonicalResidueKey(matched.residue, matched.chainId);
            const compact = compactResidueKey(matched.residue, matched.chainId);
            const hasLegacy = inspectedUnambiguousCompactKeys.has(compact) && next.has(compact);
            if (next.has(canon) || hasLegacy) {
                next.delete(canon);
                if (inspectedUnambiguousCompactKeys.has(compact)) next.delete(compact);
            } else {
                if (inspectedUnambiguousCompactKeys.has(compact)) next.delete(compact);
                next.add(canon);
            }
            return next;
        });
    };
    const run = async () => {
        setBusy(true); setError(null); setChildren([]);
        try {
            const result = await submitBinderSelected({ source_job_id: sourceJobId,
                design_ids: [...selectedDesignIds], native_sources: selectedNativeSources.map(({ job_id, artifact_id }) => ({ job_id, artifact_id })), operation,
                candidate_documents: Object.fromEntries(selectedDesignIds.filter(id => documentSelections[id]).map(id => [id, documentSelections[id]])),
                ...(launchContextId ? { launch_context_id: launchContextId } : {}),
                execution_target_id: target,
                ...(operation === 'pytorch_frustratometer' ? { frustratometer_settings: frustra }
                    : { params: { ...params } }),
            });
            setChildren(result.launched_jobs);
        } catch (reason) {
            setError(isAxiosError(reason) ? JSON.stringify(reason.response?.data?.detail ?? reason.message)
                : reason instanceof Error ? reason.message : String(reason));
        } finally { setBusy(false); }
    };
    return <section aria-label="Selected binder continuation" className="bms-binder-controls mb-4 min-w-0 text-sm"><BinderWorkflowWorkspace
        title={editor ? 'Native settings' : 'Selected candidate workspace'} sections={(editor ? ['Sources', 'Settings'] : ['Sources', 'Operations', 'Settings', 'Review']).map(label => ({ id: label.toLowerCase(), label }))}
        activeSection={section} onSectionChange={setSection}
        summary={<p>Destination: {launchContextId ? `explicit Project launch context ${launchContextId}` : 'standalone (no Project destination)'}. Source ancestry is unchanged.</p>}>
        {!editor && <h3 className="font-semibold">Continue selected candidates</h3>}
        <p>{selectedCount} selected saved molecules across all pages. Each action starts a separate model-owned round from these exact states; no diagnostic is required.</p>
        <div hidden={section !== 'sources'}><details open className="mt-2"><summary>Selected sources</summary>
            <ul className="space-y-3">{selectedDesignIds.map(id => <li className="space-y-2" key={id}>{id} · Source Job {sourceRows[id]?.owner ?? sourceJobId}
                <label>Document / state <select aria-label={`Document for ${id}`} value={JSON.stringify(documentSelections[id] ?? {})}
                    onChange={event => chooseDocument(id, event.target.value)}>
                    <option value="{}">Primary document (native default)</option>
                    {sourceRows[id]?.documents.map(doc => {
                        const selector = { artifact_id: doc.artifact_id, ...(doc.target_state != null ? { target_state: doc.target_state } : {}) };
                        return <option key={JSON.stringify(selector)} value={JSON.stringify(selector)}>{doc.target_state ?? 'Unnamed state'} · {doc.logical_path ?? doc.artifact_id}</option>;
                    })}
                    {documentSelections[id] && !sourceRows[id]?.documents.some(doc => doc.artifact_id === documentSelections[id].artifact_id && doc.target_state === documentSelections[id].target_state)
                        && Object.keys(documentSelections[id]).length > 0 && <option value={JSON.stringify(documentSelections[id])}>{documentSelections[id].target_state ?? 'Selected state'} · {documentSelections[id].artifact_id ?? 'Producer-bound document'}</option>}
                </select></label>
                <button type="button" onClick={() => setInspectId(id)}>Inspect exact source {id}</button>
                </li>)}</ul>
            <ul className="space-y-3">{selectedNativeSources.map(source => <li className="space-y-2" key={nativeSourceKey(source)}>{source.document?.logical_path ?? source.artifact_id} · Source Job {source.job_id} · Exact artifact {source.artifact_id} · {source.document?.target_state ?? 'Native state'}
                <button type="button" onClick={() => setInspectId(nativeSourceKey(source))}>Inspect exact native source {source.artifact_id}</button>
            </li>)}</ul>
            {sourceError && <p>Document inventory unavailable: {sourceError}. Primary selection and submitted exact identities remain available.</p>}
        </details>
        {inspectionDocument && <section aria-label="Exact selected source inspection">
            <p>Inspecting {firstSelectedId} · {inspectedNative?.artifact_id ?? inspectedDocument?.artifact_id ?? 'Design primary document'}. Inspection does not change the selected document.</p>
            {inspectionDocument.format !== 'fasta' && <EpitopeMolstarViewer pdbData={inspectedModel?.content ?? inspectionDocument.content} format={inspectionDocument.format} documentId={`${firstSelectedId}:${inspectedDocument?.artifact_id ?? 'primary'}:${inspectedModel?.number ?? 'all-models'}`} defaultFullView selectedResidues={inspectionResidues} onResidueClick={toggleInspectedResidue} />}
            {inspectionDocument.models.length > 1 && <label>Inspected model<select aria-label="Inspected model" value={inspectionModel ?? ''} onChange={event => { setInspectionModel(Number(event.target.value)); setInspectionResidues(new Set()); }}><option value="" disabled>Choose a model for residue inspection</option>{inspectionDocument.models.map(model => <option key={model.number} value={model.number}>{model.number}</option>)}</select></label>}
            <EpitopeSelector chains={inspectedChains} selectedResidues={inspectionResidues} onSelectionChange={setInspectionResidues} selectedLabel="Inspected author residues" />
            {fields.filter((field: UntypedApiValue) => ['fixed_positions', 'ppiflow_fixed_positions', 'epitope_residues'].includes(field.name)).map((field: UntypedApiValue) => <button key={field.name} type="button" onClick={() => {
                const positions = inspectedChains.flatMap(chain => chain.residues
                    .filter(residue => isResidueSelected(residue, inspectionResidues, inspectedUnambiguousCompactKeys, chain.id))
                    .map(residue => canonicalResidueKey(residue, chain.id)));
                updateParam(field.name, positions.join(','));
            }}>Use inspected author residues as {field.label || field.name.replaceAll('_', ' ')}</button>)}
            <p>Native masks remain explicit settings. No CDR, interface or chain-role inference is performed.</p>
        </section>}
        {inspectionError && operation !== 'pytorch_frustratometer' && <p>Source inspection unavailable: {inspectionError}</p>}
        </div>
        <div hidden={section !== 'operations'}><label>Operation <select aria-label="Binder continuation operation" value={operation} onChange={e => setOperation(e.target.value as BinderOperation)}>
            <option value="refine">Independent repack, anchors and native antibody/nanobody flow</option>
            <option value="fampnn">FA-MPNN binder sequence redesign</option>
            <option value="proteinmpnn">ProteinMPNN sequence design</option>
            <option value="protonpottsmpnn">ProtonPottsMPNN pH-specific sequence redesign</option>
            <option value="caliby">Caliby</option>
            <option value="predict_boltz2">Boltz-2 protein complex prediction</option>
            <option value="predict_protenix">Protenix protein complex prediction</option>
            <option value="predict_opendde">OpenDDE v2 protein complex prediction</option>
            <option value="pytorch_frustratometer">PyTorch Frustratometer</option>
        </select></label><p>Choose one model-owned action. Repack, anchors, flow and redesign switches remain independently editable in Settings.</p></div>
        <div hidden={section !== 'settings'}>{editor && operation.startsWith('predict_') && <p>Blind prediction retains native bond chemistry and supported affinity requests. Templates, Protenix pose constraints, Boltz pocket/contact restraints and ESMFold2 distogram conditioning are excluded by the existing source-binding receiver; historical drafts are retained, not applied to the child.</p>}{operation === 'pytorch_frustratometer' ? <>
            <FrustratometerSettingsPanel value={frustra} onChange={setFrustra}
                availableChains={inspectedModel?.chains.map(chain => chain.id)} />
            {inspectionError && <p role="status">Source inspection unavailable: {inspectionError}. The model owner resolves the selected inputs at submission.</p>}
        </> : operation === 'protonpottsmpnn' ? <Suspense fallback={<p>Loading native redesign settings…</p>}><ProtonPottsSettings selected parameters={fields.filter((p: UntypedApiValue) => p.name !== 'target_pdb')} values={params} onChange={updateParam}
            renderScalar={param => <ParamField key={param.name} param={displayParameter(param)} params={params} updateParam={updateParam} setShowFileBrowser={setFileField} setActiveSequenceField={setSequenceField} setShowSequenceManager={setShowSequences} ligandPresets={[]} />} /></Suspense> : <>
            {!model && !error && <p role="status">Loading model settings…</p>}
            {operation === 'predict_opendde' && (
                <div className="mb-3">
                    <OpenDDEBinderConstraintEditor
                        value={{
                            distance_constraint: params.distance_constraint,
                            constraint: params.constraint,
                            opendde_use_tfg_guidance: params.opendde_use_tfg_guidance,
                            opendde_tfg_rigid: params.opendde_tfg_rigid,
                        }}
                        onChange={updateOpenDDEConstraints}
                        enableTf32={params.opendde_enable_tf32 !== false}
                        selectedHotspots={[...inspectionResidues]}
                        binderEntityIndices={openddeEntityLayout.binderEntityIndices}
                        targetEntityIndex={openddeEntityLayout.targetEntityIndex}
                        targetChains={openddeEntityLayout.targetChains.length > 0 ? openddeEntityLayout.targetChains : undefined}
                        targetChainResidues={openddeEntityLayout.targetChainResidues}
                    />
                </div>
            )}
            <SequenceDesignerSettings fields={fields} groupForField={editor ? field => nativeParameterDisplay(field, params).applicable && field.display_applicable !== false ? (field.group ?? "Native settings") : "Retained inactive settings" : undefined} renderField={(param: UntypedApiValue) => param.read_only ? <p key={param.name}>{param.label || param.name}: {String(Object.hasOwn(params, param.name) ? params[param.name] : displayParameter(param).default ?? 'Not specified')} · profile fixed{param.fixed_reason || param.unavailable_reason ? ` · ${param.fixed_reason || param.unavailable_reason}` : ''}{param.authority ? ` · ${param.authority}` : ''}</p> : editor && operation.startsWith('predict_') && blindFixedParameters.has(param.name) ? <p key={param.name}>{param.label || param.name}: off · blind prediction uses the current sequence and independent target, not this pose.</p> : param.name === 'ppiflow_protein_scaffold_contig' ? <section key={param.name}><label>{param.label || param.name}<input aria-label={param.name} type="text" value={params[param.name] ?? ''} onChange={event => updateParam(param.name, event.target.value)} /></label><p>{param.description}</p></section> : param.name === 'manual_cdr_definitions' ? <section key={param.name} aria-label="Manual native CDR definitions">
                <h4>Manual native CDR definitions</h4><p>Assign author residues from the inspected source; no automatic region inference.</p>
                <label>CDR source chain<select aria-label="CDR source chain" value={cdrChain} onChange={event => setCdrChain(event.target.value)}><option value="">First inspected chain</option>{inspectedModel?.chains.map(chain => <option key={chain.id} value={chain.id}>{chain.id}</option>)}</select></label>
                <CDRRangeSelector activeChain={cdrChain || undefined} chains={inspectedModel?.chains ?? []} cdrDefinitions={(Array.isArray(params[param.name]) ? params[param.name] : []).map((row: UntypedApiValue) => ({ ...row, residues: new Set<string>(row.residues ?? []) }))}
                    onDefinitionsChange={(rows: CDRDefinition[]) => updateParam(param.name, rows.map(row => ({ ...row, residues: [...row.residues] })))} />
                {!inspectedModel && <button type="button" onClick={() => { setInspectId(firstSelectedId); setSection('sources'); }}>Inspect source to define regions</button>}
            </section> : param.name === 'cdr_positions_by_loop' ? <fieldset key={param.name}><legend>Native loop positions</legend><p>Explicit native numeric positions, independent of manual author-residue definitions.</p>
                {Object.entries(params[param.name] ?? {}).map(([loop, raw]) => <div key={loop}><span>{loop}</span>{(Array.isArray(raw) ? raw : []).map((position, index, positions) => <label key={index}>{loop} position {index + 1}<input aria-label={`${loop} position ${index + 1}`} type="number" step={1} value={position} onChange={event => { if (event.target.value !== '') updateParam(param.name, { ...params[param.name], [loop]: positions.map((value, i) => i === index ? Number(event.target.value) : value) }); }} /><button type="button" onClick={() => updateParam(param.name, { ...params[param.name], [loop]: positions.filter((_, i) => i !== index) })}>Remove {loop} position {index + 1}</button></label>)}
                    <button type="button" onClick={() => { const next = { ...params[param.name] }; delete next[loop]; updateParam(param.name, next); }}>Remove loop {loop}</button>
                </div>)}
                <form onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); const loop = String(data.get('loop')); const position = Number(data.get('position')); updateParam(param.name, { ...params[param.name], [loop]: [...(params[param.name]?.[loop] ?? []), position] }); }}><label>Loop ID<input name="loop" aria-label="Native loop ID" required /></label><label>Position<input name="position" aria-label="Native loop position" type="number" step={1} required /></label><button type="submit">Add native loop position</button></form>
            </fieldset> : (['sequence', 'dna', 'rna'].includes(param.preset_type) || param.type === 'text' && param.ui_control !== 'textarea') ? <section key={param.name} aria-label={param.label || param.name}>
                <label>{param.label || param.name}<textarea aria-label={param.label || param.name} value={params[param.name] ?? ''} onChange={event => updateParam(param.name, event.target.value)} /></label>
                <p>{param.description}</p><button type="button" onClick={() => { setSequenceField(param.name); setShowSequences(true); }}>Choose saved sequence for {param.label || param.name}</button>
                {inspectedModel?.chains.map(chain => <button key={chain.id} type="button" onClick={() => updateParam(param.name, chain.sequence)}>Use inspected chain {chain.id} sequence for {param.label || param.name}</button>)}
                <p>Sequence selection changes only this native field; it does not assign chain roles or create coordinates.</p>
            </section> : param.schema || ['array', 'object', 'json', 'string_list'].includes(param.type) ? <InvocationNativeSettings showAdditional={false} key={param.name} call={{ model_id: models[operation], mode: editor?.mode ?? modes[operation], params }} fields={[param]} prediction={!!editor && operation.startsWith('predict_')} onChange={next => { if (editor) editor.onChange(next); else setSettings(previous => ({ ...previous, [operation]: next })); }} /> : <ParamField
                key={param.name} param={displayParameter(param)} params={params}
                updateParam={updateParam}
                setShowFileBrowser={name => { setFileField(name); if (name) void browseFiles('/'); }} setActiveSequenceField={setSequenceField} setShowSequenceManager={setShowSequences} ligandPresets={[]} />} />
        </>}
        {fields.filter((field: UntypedApiValue) => nativeParameterDisplay(field, params).nullable).map((field: UntypedApiValue) => <button key={`null:${field.name}`} type="button" onClick={() => updateParam(field.name, null)}>Clear {field.label || field.name} (null)</button>)}
        {!editor && <ExecutionTargetPicker value={target} onChange={setTarget} disabled={busy} />}
        {fileField && <section aria-label="Native input file browser"><h4>Choose {fileField}</h4>
            <StructuralSourceFiles allowSequence onSelect={source => { updateParam(fileField, source.path); setFileField(null); }} />
            <p>{fileFolder}</p>{fields.find((field: UntypedApiValue) => field.name === fileField)?.type === 'directory' && <button type="button" onClick={() => { updateParam(fileField, fileFolder); setFileField(null); }}>Use this native input directory</button>}<button type="button" onClick={() => void browseFiles('/' + fileFolder.split('/').filter(Boolean).slice(0, -1).join('/'))}>Parent folder</button>
            {fileEntries.map(entry => <button key={entry.path} type="button" onClick={() => { if (entry.is_directory) void browseFiles(entry.path); else { updateParam(fileField, entry.path); setFileField(null); } }}>{entry.name}</button>)}
            <button type="button" onClick={() => setFileField(null)}>Close file browser</button></section>}
        {showSequences && <SequenceManager onClose={() => setShowSequences(false)} onSelect={sequence => { updateParam(sequenceField, sequence.sequence); setShowSequences(false); }} />}
        </div>
        <div hidden={section !== 'review'}><h4>Review selected request</h4>
            <p>Source Job {sourceJobId}; {selectedCount} exact selected candidates. Operation: {operation}.</p>
            <BindCraft2SettingsReadback value={{ design_ids: selectedDesignIds, native_sources: selectedNativeSources.map(({ job_id, artifact_id }) => ({ job_id, artifact_id })), candidate_documents: Object.fromEntries(selectedDesignIds.filter(id => documentSelections[id]).map(id => [id, documentSelections[id]])), execution_target_id: target, ...(operation === 'pytorch_frustratometer' ? { frustratometer_settings: frustra } : { params }) }} />
        </div>
        {!editor && <button type="button" disabled={busy || !selectedCount || (operation !== 'pytorch_frustratometer' && !model)} onClick={() => void run()}>Run selected operation</button>}
        {busy && <p role="status">Submitting selected operation…</p>}
        {error && <p role="alert">{error}</p>}
        {children.map((child, index) => <p role="status" key={child.id}>{childQueries[index]?.data?.status ?? 'Queued'} {child.name} ({child.id}). <button type="button" onClick={() => onOpenJob(child.id)}>Open child Job</button></p>)}
    </BinderWorkflowWorkspace></section>;
}

export default function BinderSelectedControls(props: BinderSelectedControlsProps) {
    const [legacyOpen, setLegacyOpen] = useState(false);
    return <><BinderNextRound {...props} renderEditor={editor => <BinderOperationEditor {...props}
        selectedDesignIds={editor.candidateRefs?.flatMap(ref => ref.kind === 'design' ? [ref.design_id] : []) ?? props.selectedDesignIds}
        selectedNativeSources={editor.candidateRefs?.flatMap(ref => ref.kind === 'native_document' ? [props.selectedNativeSources?.find(source => source.job_id === ref.job_id && source.artifact_id === ref.artifact_id && source.document?.target_state === ref.target_state && source.document?.model === ref.model) ?? readRoundStorage<Record<string, NativeCandidateSource>>(props.sourceJobId, 'native-documents', {})[candidateKey(ref)] ?? { job_id: ref.job_id, artifact_id: ref.artifact_id, document: { artifact_id: ref.artifact_id, ...(ref.target_state != null ? { target_state: ref.target_state } : {}), ...(ref.model != null ? { model: ref.model } : {}) } }] : []) ?? props.selectedNativeSources}
        candidateDocuments={{ ...props.candidateDocuments, ...Object.fromEntries(editor.candidateRefs?.flatMap(ref => ref.kind === 'design' && ref.document ? [[ref.design_id, ref.document]] : []) ?? []) }}
        editor={editor} />} />
        <details onToggle={event => { if (event.currentTarget.open) setLegacyOpen(true); }}><summary>Other model operations and source tools</summary>{props.onLegacyFullLoop && <button type="button" onClick={props.onLegacyFullLoop}>Legacy full-loop refinement</button>}{legacyOpen && <BinderOperationEditor {...props} />}</details></>;
}
