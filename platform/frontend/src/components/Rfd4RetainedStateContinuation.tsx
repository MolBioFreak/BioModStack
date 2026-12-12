import { useState } from 'react';
import type { StructureSourceSelection } from '../lib/api';
import type { NativeGenerationPage } from '../lib/nativeBinderResults';
import { continuationHref } from '../lib/deNovoContinuation';
import { sourceResultReturn } from '../lib/sourceResultReturn';

/** State membership is not inferred from filenames or neighboring records. */
export function Rfd4RetainedStateContinuation({ page, source, candidate, jobId, launchContextId, nativeScope }: {
    page: NativeGenerationPage;
    source: StructureSourceSelection;
    candidate?: string;
    jobId?: string;
    launchContextId?: string | null;
    nativeScope?: string;
}) {
    const [selected, setSelected] = useState('');
    const [seed, setSeed] = useState('');
    const states = page.artifacts?.filter(item => item.role === 'sampling_state') ?? [];
    if (!states.length) return null;
    const state = states.find(item => item.artifact_id === selected);
    const row = page.records.find(item => item.candidate_key === candidate);
    const relations = Array.isArray(row?.relations) ? row.relations as Array<{ artifact_id?: string; scope?: string }> : [];
    const association = relations.find(item => item.artifact_id === selected);
    const href = state?.source_path ? new URL(continuationHref(source, 'rfd4_state'), window.location.origin) : undefined;
    const sourceJobId = jobId ?? source.job_id ?? (source.candidate && 'job_id' in source.candidate ? source.candidate.job_id : undefined);
    if (href && state) {
        href.searchParams.set('rfd4_state', JSON.stringify({
            path: state.source_path,
            artifact_id: state.artifact_id,
            ...(sourceJobId ? { source_job_id: sourceJobId } : {}),
            sha256: state.sha256,
            ...(seed.trim() && Number.isSafeInteger(Number(seed)) ? { seed: Number(seed) } : {}),
        }));
    }
    if (href) {
        const back = new URL(window.location.href);
        if (candidate) back.searchParams.set('native_candidate', candidate);
        if (source.document?.artifact_id) back.searchParams.set('artifact_id', source.document.artifact_id);
        if (source.document?.target_state != null) back.searchParams.set('target_state', source.document.target_state); else back.searchParams.delete('target_state');
        if (source.model_number != null) back.searchParams.set('model_number', String(source.model_number)); else back.searchParams.delete('model_number');
        if (nativeScope && nativeScope !== 'all') back.searchParams.set('native_scope', nativeScope);
        if (launchContextId) {
            href.searchParams.set('launch_context_id', launchContextId);
            back.searchParams.set('launch_context_id', launchContextId);
        }
        const rawBack = `${back.pathname}${back.search}${back.hash}`;
        href.searchParams.set('return_to', sourceResultReturn(rawBack) ?? rawBack);
    }
    return <section aria-label="Retained RFD4 sampling state" className="my-3 space-y-2">
        <h5>Retained sampling state continuation</h5>
        <p>Choose the native state deliberately. {association ? `The producer records an exact ${association.scope ?? 'native'} association. A checkpoint batch is not a final-candidate lineage claim.` : 'Association with this molecule is not reported in this publication; no filename-based association is assumed.'} This opens a new editor, not Jobs resume or interrupted RNG replay.</p>
        <label>Sampling state<select aria-label="RFD4 retained state" value={selected} onChange={event => setSelected(event.target.value)}><option value="">Choose retained state</option>{states.map(state => <option key={state.artifact_id} value={state.artifact_id}>{state.path}</option>)}</select></label>
        <label>Continuation seed<input aria-label="RFD4 continuation seed" type="number" value={seed} onChange={event => setSeed(event.target.value)} /></label>
        {href && <a href={`${href.pathname}${href.search}`}>Continue retained RFD4 state</a>}
    </section>;
}
