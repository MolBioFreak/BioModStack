import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import './alignmentPage.css';
import AlignmentWorkspace from './AlignmentWorkspace';
import { ProjectAttachmentDialog } from '../project-manager/ProjectAttachmentDialog';
import { alignmentViewers } from './lazyViewers';
import AlignmentEditor from './AlignmentEditor';
import { MOLECULAR_ALIGNMENT_PARAM } from './MolecularAlignmentSources';
import AlignmentLibrary from './AlignmentLibrary';
import AlignmentComparison from './AlignmentComparison';
import AlignmentOperationResult from './AlignmentOperationResult';
import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { jobPollingInterval } from '../../lib/queryPolling';
import { api, type Job } from '../../lib/api';
import { RemoteResultsPrompt } from '../RemoteResultsPrompt';
import { RemoteDiagnosticsPrompt } from '../RemoteDiagnosticsPrompt';
import type { AlignmentDocument, AlignmentMolecule, AlignmentOutputCheck, AlignmentSimilarity } from '../../lib/alignmentCoordinates';
import { ProjectWorkflowSetupBanner, useProjectWorkflowSetup } from '../project-manager/ProjectWorkflowSetup';
import { projectManagerErrorMessage, listGlobalExperiments, listDomainExperiments } from '../../lib/projectManager';
import { downloadLabel, errorText, statusText } from './alignmentText';

type SupportSample = {artifact_id: string; logical_path: string | null; numerator: number; denominator: number; fraction: number | null; matched_rows: number; rows_with_unknown_mapping: number};
type Support = {receipt_id: string; reference_artifact_id: string; report: {method: string; interpretation: string; denominator_policy: string; sample_count: number; numerator: number; denominator: number; fraction: number | null; samples: SupportSample[]}};

export function EnsembleSupport({projectId, receiptId, reference, artifacts}: {projectId: string; receiptId: string; reference: string; artifacts: {id: string; logical_path?: string | null}[]}) {
    const [selected, setSelected] = useState<string[]>([]);
    const [domain, setDomain] = useState('');
    const [molecule, setMolecule] = useState('protein');
    const [jobId, setJobId] = useState('');
    const prefix = `/api/family-msa/projects/${encodeURIComponent(projectId)}`;
    const domains = useQuery({queryKey: ['alignment-ensemble-domains', projectId], queryFn: async () => (await Promise.all((await listGlobalExperiments(projectId)).map(async e => (await listDomainExperiments(projectId, e.id)).map(d => ({id: d.id, label: `${e.name} / ${d.name}`}))))).flat()});
    const operation = useQuery({queryKey: ['alignment-ensemble-operation', projectId, jobId], enabled: Boolean(jobId), queryFn: async ({signal}) => (await api.get<{status: string; artifact_url: string | null; error_message: string | null}>(`${prefix}/operations/${encodeURIComponent(jobId)}`, {signal})).data, refetchInterval: q => !q.state.data || ['queued', 'running', 'pending'].includes(q.state.data.status) ? jobPollingInterval(3000, q) : false, refetchIntervalInBackground: false});
    const report = useQuery({queryKey: ['alignment-ensemble-report', projectId, jobId], enabled: Boolean(operation.data?.artifact_url), queryFn: async ({signal}) => (await api.get<Support>(`${prefix}/operations/${encodeURIComponent(jobId)}/artifact`, {signal})).data});
    const result = report.data;
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const fraction = (x: number | null | undefined) => x == null ? '—' : x.toFixed(3);
    const nameOf = (id: string) => { const index = artifacts.findIndex(a => a.id === id); return artifacts[index]?.logical_path || `Alignment ${index + 1}`; };
    return <section aria-label="Ensemble support"><h2>Ensemble support</h2>
        <p title={reference}>Reference: {nameOf(reference)}. Pick alignments to check against the reference.</p>
        <p className="alignment-hint">Ensemble support checks how often the reference's lined-up pairs also appear in the other alignments (for example a MUSCLE ensemble). Values near 1 mean the alignment is stable; low values flag regions you shouldn't trust.</p>
        <label>Molecule <select value={molecule} onChange={e => setMolecule(e.target.value)}><option value="protein">Protein</option><option value="dna">DNA</option><option value="rna">RNA</option></select></label>
        <label>Save to experiment <select value={domain} onChange={e => setDomain(e.target.value)}><option value="">Choose experiment</option>{domains.data?.map(d => <option key={d.id} value={d.id}>{d.label}</option>)}</select></label>
        {artifacts.map(a => <label key={a.id}><input type="checkbox" checked={selected.includes(a.id)} onChange={e => setSelected(old => e.target.checked ? [...old, a.id] : old.filter(id => id !== a.id))}/><span title={a.id}>{nameOf(a.id)}</span> </label>)}
        <button disabled={busy || !domain || !selected.length || Boolean(jobId && (!operation.data || ['queued', 'running', 'pending'].includes(operation.data.status)))} onClick={async () => { setBusy(true); setError(''); setJobId(''); try {
            setJobId((await api.post<{job_id: string}>(`${prefix}/operations`, {operation: 'ensemble-support', molecule, domain_experiment_id: domain, name: 'Ensemble support', inputs: {receipt_id: receiptId, reference_artifact_id: reference, member_artifact_ids: selected}})).data.job_id);
        } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }}>Compute ensemble support</button>
        {jobId && <p role="status">Ensemble support: {statusText(operation.data?.status)}. <a href={`/jobs/${encodeURIComponent(jobId)}`} title={jobId}>Open job</a></p>}
        {(error || domains.error || operation.error || report.error || operation.data?.error_message) && <p role="alert">Ensemble support failed: {error || (domains.error || operation.error || report.error ? errorText(domains.error || operation.error || report.error) : operation.data?.error_message)}</p>}
        {result && <div><p title={[result.report.method, result.report.denominator_policy, result.report.interpretation].filter(Boolean).join(' · ')}>Support: {fraction(result.report.fraction)} ({result.report.numerator} of {result.report.denominator} pairs) across {result.report.sample_count} samples.</p>
            <ul>{result.report.samples.map((s, i) => <li key={`${s.artifact_id}:${i}`} title={s.artifact_id}>{s.logical_path || nameOf(s.artifact_id)}: {fraction(s.fraction)} ({s.numerator} of {s.denominator} pairs); {s.matched_rows} rows matched; {s.rows_with_unknown_mapping} rows not fully matched</li>)}</ul></div>}
    </section>;
}

/** Receives exact Job or Project receipt identities. */
export default function AlignmentPage() {
    const { jobId: routeJobId, resultId } = useParams<{ jobId?: string; resultId?: string }>();
    const location = useLocation();
    const navigate = useNavigate();
    const [saveOpen, setSaveOpen] = useState(false);
    const setup = useProjectWorkflowSetup();
    const query = new URLSearchParams(location.search);
    // Historical receipts can still carry the Job query form.
    const jobId = routeJobId || (location.pathname === '/alignments' ? query.get('job_id') : null);
    // Project Results continuations use workspace_id; direct setup routes use project_id.
    const projectId = query.get('project_id') || query.get('workspace_id');
    const receiptId = query.get('receipt_id') || resultId;
    const base = projectId && receiptId ? `/api/family-msa/projects/${encodeURIComponent(projectId)}/receipts/${encodeURIComponent(receiptId)}` : jobId ? `/api/family-msa/jobs/${encodeURIComponent(jobId)}` : null;
    const [selection, setSelection] = useState<{base: string | null; id: string}>({base: null, id: ''});
    const job = useQuery({
        queryKey: ['alignment-result-job', jobId],
        queryFn: async ({ signal }) => (await api.get<Job & {params?: {managed_operation?: {project_id: string; request: {operation: string}}}}>(`/api/jobs/${encodeURIComponent(jobId!)}`, { signal })).data,
        enabled: Boolean(jobId && !(projectId && receiptId)), retry: false,
        refetchInterval: q => !q.state.data || ['queued', 'running'].includes(q.state.data.status) ? jobPollingInterval(3000, q) : false,
        refetchIntervalInBackground: false,
    });
    const managedOperation = job.data?.params?.managed_operation;
    const manifest = useQuery({
        queryKey: ['alignment-result-manifest', base],
        queryFn: async ({ signal }) => (await api.get<{artifacts: {id: string; role: string; logical_path?: string | null}[]; import_provenance?: {shared_states?: {dataset_id: string | null}[]}}>(base!, { signal })).data,
        enabled: Boolean(base && !managedOperation), retry: false,
        refetchInterval: q => jobId && !(projectId && receiptId) && (!job.data || ['queued', 'running'].includes(job.data.status)) && !q.state.data ? jobPollingInterval(3000, q) : false,
        refetchIntervalInBackground: false,
    });
    useEffect(() => {
        if (job.data && !managedOperation && !['queued', 'running'].includes(job.data.status) && !manifest.data) void manifest.refetch();
        // Only the status transition triggers the final read.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [job.data?.status, base]);
    const artifacts = manifest.data?.artifacts ?? [];
    const alignments = artifacts.filter(x => x.role === 'alignment');
    const sourceMetadata = artifacts.find(x => x.role === 'source_metadata');
    const observations = useQuery({
        queryKey: ['alignment-source-observations', base, sourceMetadata?.id],
        queryFn: async ({ signal }) => (await api.get<{format_observations?: string[]}>(`${base}/artifacts/${encodeURIComponent(sourceMetadata!.id)}`, { signal })).data.format_observations ?? [],
        enabled: Boolean(base && sourceMetadata), retry: false,
    });
    const pinned = query.get('artifact_id');
    const selected = selection.base === base ? selection.id : (alignments.find(a=>a.id===pinned)?.id ?? '');
    const member = selected || (!pinned && alignments.length === 1 ? alignments[0].id : '');
    const pinnedRow = member && member===pinned ? query.get('row_id') : null;
    const documentQuery = useQuery({
        queryKey: ['alignment-result-document', base, member],
        queryFn: async ({ signal }) => {
            const { data } = await api.get<{result_id: string; molecule?: AlignmentMolecule | null; output_check?: AlignmentOutputCheck | null; similarity?: AlignmentSimilarity; rows: {row_id: string; label: string; aligned: string; source_member_id?: string | null; occurrence_id?: string | null; source_positions?: (number | null)[] | null; source_orientation?: 'forward' | 'reverse_complement' | null}[]}>(`${base}/documents/${encodeURIComponent(member)}`, { signal });
            return {resultId: data.result_id, molecule: data.molecule ?? undefined, outputCheck: data.output_check ?? undefined, similarity: data.similarity, rows: data.rows.map(row => ({rowId: row.row_id, label: row.label, aligned: row.aligned, sourceMemberId: row.source_member_id ?? undefined, occurrenceId: row.occurrence_id ?? undefined, sourcePositions: row.source_positions ?? undefined, sourceOrientation: row.source_orientation ?? undefined}))} satisfies AlignmentDocument;
        },
        enabled: Boolean(base && member), retry: false,
    });
    const document = documentQuery.data;
    const saveSource = useMemo(() => jobId && manifest.data &&
        ['family_msa_protein', 'family_msa_nucleic'].includes(job.data?.model_id || '') ? {
        adapterId: `bms.family-msa.${job.data!.model_id}.adapter.v1`, entityId: jobId,
        label: job.data?.name || 'Alignment result', availability: 'available',
    } : undefined, [jobId, job.data?.model_id, job.data?.name, manifest.data]);
    const error = manifest.error || documentQuery.error || job.error;
    const [selectedModel, setSelectedModel] = useState('family_msa_protein');
    const [selectedMolecule, setSelectedMolecule] = useState<'protein' | 'dna' | 'rna'>('protein');
    const queryModel = query.get('model');
    const model = queryModel === 'family_msa_protein' || queryModel === 'family_msa_nucleic' ? queryModel : selectedModel;
    const section = location.pathname.endsWith('/compare') ? 'Compare' : location.pathname.endsWith('/new') || (location.pathname === '/alignments' && query.has('model')) ? 'New' : 'Library';
    if (jobId && managedOperation) return <div className="alignment-page"><AlignmentOperationResult jobId={jobId} projectId={managedOperation.project_id} operation={managedOperation.request.operation}/></div>;
    return <div className="alignment-page">
        {setup.active && setup.isLoading && <p role="status">Loading Project workflow setup…</p>}
        {setup.active && setup.error && <p role="alert">Project workflow setup unavailable: {projectManagerErrorMessage(setup.error)}</p>}
        {setup.setup && <ProjectWorkflowSetupBanner setup={setup.setup} />}
        <header className="alignment-page-header"><div><h1>Alignments</h1><p>Build, inspect and compare sequence alignments. <strong>Library</strong> lists saved alignments, <strong>New</strong> runs one, <strong>Compare</strong> checks two against each other.</p></div>
        <nav aria-label="Alignment sections" className="alignment-page-nav">
            {(['Library', 'New', 'Compare'] as const).map(name => <Link key={name} aria-current={section === name ? 'page' : undefined} to={{ pathname: `/alignments/${name.toLowerCase()}`, search: setup.active ? location.search : projectId ? `?project_id=${encodeURIComponent(projectId)}` : '' }}>{name}</Link>)}
        </nav></header>
        {base && document && <div className="alignment-save-status">
            {projectId && receiptId ? <p>Saved in this Project. <Link to={`/projects/${encodeURIComponent(projectId)}`}>Open Project</Link> · <Link to={`/alignments/library?project_id=${encodeURIComponent(projectId)}`}>Project alignment library</Link></p> : saveSource && <><button onClick={() => setSaveOpen(true)}>Save to Project</button><span>Save this result to make it available from the Project page.</span></>}
        </div>}
        {saveSource && <ProjectAttachmentDialog open={saveOpen} source={saveSource} initialProjectId={projectId || undefined} onClose={() => setSaveOpen(false)} onAttached={(savedReceipt, _revision, destination) => {
            if (savedReceipt && destination) { setSaveOpen(false); navigate(`/alignments/results/${encodeURIComponent(savedReceipt)}?project_id=${encodeURIComponent(destination.projectId)}`); }
        }}/>}
        {jobId && job.data && <>
            <RemoteResultsPrompt job={{ ...job.data, id: job.data.id || jobId }} />
            <RemoteDiagnosticsPrompt job={{ ...job.data, id: job.data.id || jobId }} />
        </>}
        {base && !manifest.data && !error && <p role="status">Waiting for alignment result{job.data?.status ? ` (Job ${job.data.status})` : ''}…</p>}
        {base && manifest.data && !alignments.length && <p role="status">This result has no alignment file. <button onClick={() => void manifest.refetch()}>Retry</button></p>}
        {error && <div role="alert">Alignment result unavailable: {errorText(error)} <button onClick={() => { if (job.error) void job.refetch(); if (manifest.error) void manifest.refetch(); if (documentQuery.error) void documentQuery.refetch(); }}>Retry</button></div>}
        {observations.error && <p role="status">File notes unavailable; the original file can still be downloaded.</p>}
        {document?.outputCheck && document.outputCheck.status !== 'valid' && document.outputCheck.status !== 'not_alignment' && <section aria-label="Output check" className="alignment-output-check"><h2>Output check</h2><p>The aligned sequences don't exactly match the input. Check these before relying on identity numbers:</p><ul>{document.outputCheck.errors.map((item, index) => <li key={index}>{item}</li>)}</ul></section>}
        {Boolean(observations.data?.length) && <section aria-label="File notes"><h2>File notes</h2><ul>{observations.data?.map((item, index) => <li key={index}>{item}</li>)}</ul></section>}
        {base && alignments.length > 1 && <label>Alignment <select value={selected} onChange={e => setSelection({base, id: e.target.value})}><option value="">Choose an alignment</option>{alignments.map((x, index) => <option key={x.id} value={x.id}>{x.logical_path || `Alignment ${index + 1}`}</option>)}</select></label>}
        {projectId && receiptId && member && alignments.length > 1 && <EnsembleSupport key={`${projectId}:${receiptId}:${member}`} projectId={projectId} receiptId={receiptId} reference={member} artifacts={alignments}/>}
        {!base && !resultId && section === 'New' && <AlignmentEditor key={`${model}:${JSON.stringify(query.getAll(MOLECULAR_ALIGNMENT_PARAM))}`} model={model} initialMolecule={queryModel === 'family_msa_nucleic' ? (query.get('molecule') === 'rna' ? 'rna' : 'dna') : queryModel ? undefined : selectedMolecule} onModelChange={queryModel ? undefined : (next, molecule) => { setSelectedMolecule(molecule); setSelectedModel(next); }}/>}
        {!base && !resultId && section === 'Library' && <AlignmentLibrary initialProject={projectId}/>}
        {!base && !resultId && section === 'Compare' && <AlignmentComparison key={projectId || ''} initialProject={projectId} savedState={query.get('shared_state_id')} operationJob={query.get('operation_job_id')}/> }
        {base && manifest.data && pinned && !member && <p role="status">Pinned alignment unavailable.</p>}
        {document && pinnedRow && !document.rows.some(r=>r.rowId===pinnedRow) && <p role="status">Pinned row unavailable in this alignment.</p>}
        {base && <AlignmentWorkspace key={JSON.stringify([base,member,pinnedRow])} initialRowId={pinnedRow??undefined} importedStateIds={(manifest.data?.import_provenance?.shared_states ?? []).flatMap(item => item.dataset_id ? [item.dataset_id] : [])} viewers={alignmentViewers} projectLabel={setup.setup?.project_label || projectId || undefined} projectId={projectId || undefined} receiptId={projectId ? receiptId || undefined : undefined} document={document} referenceSimilarityUrl={base && member ? `${base}/documents/${encodeURIComponent(member)}/similarity` : undefined} downloads={base ? artifacts.map(x => ({label: downloadLabel(x.role, x.logical_path), href: `${base}/artifacts/${encodeURIComponent(x.id)}`})) : []} /> }
    </div>;
}
