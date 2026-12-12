import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../lib/api';
import { cmArtifactUrl, type CmArtifact, type CmCandidatePhysicality } from './conformationalMappingApi';
import { formatCandidatePhysicalityLabel, type CmCandidate } from './conformationalMappingSemantics';

export function CandidatePhysicalityBadge({
    physicality,
    className = '',
}: {
    physicality?: CmCandidatePhysicality | null;
    className?: string;
}) {
    const status = physicality?.status ?? 'not_checked';
    const tone = status === 'passed'
        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
        : status === 'rejected'
            ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
            : 'border-slate-700 bg-slate-800/70 text-slate-300';
    return (
        <span
            data-cm-candidate-physicality={status}
            className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-medium ${tone} ${className}`.trim()}
        >
            {formatCandidatePhysicalityLabel(physicality)}
        </span>
    );
}

const object = (value: unknown): Record<string, unknown> | null =>
    value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;

/** Only scalar interpretation is shared; backend sidecar schemas are not interchangeable. */
export function candidateConfidenceSummary(backend: string, candidate: CmCandidate, payload: unknown) {
    const body = object(payload);
    if (!body) throw new Error('Native confidence payload is not an object.');
    if (backend === 'confornets') {
        const coordinates = object(body.backend_coordinates);
        if (body.schema_name !== 'cm_confornets_confidence' || body.schema_version !== 1
            || body.candidate_id !== candidate.candidate_id || !coordinates
            || Object.keys(coordinates).length !== Object.keys(candidate.backend_coordinates).length
            || Object.entries(candidate.backend_coordinates).some(([key, value]) => coordinates[key] !== value)
            || typeof body.status !== 'string' || !object(body.metrics)) {
            throw new Error('ConforNets confidence schema or candidate identity does not match.');
        }
        return { metrics: body.status === 'computed' ? body.metrics as Record<string, unknown> : {}, status: body.status,
            reason: typeof body.reason === 'string' ? body.reason : null };
    }
    if ((backend !== 'protenix_v2_ensemble' && backend !== 'opendde_v2_ensemble') || 'schema_name' in body || !['plddt', 'gpde', 'ptm', 'iptm', 'ranking_score'].some(key => typeof body[key] === 'number')) {
        throw new Error(`Native ${backend === 'opendde_v2_ensemble' ? 'OpenDDE v2' : 'Protenix'} summary confidence is unavailable in this payload.`);
    }
    return { metrics: body, status: 'retained native summary', reason: null };
}

const BIOEMU2_RUN_LEVEL_ARTIFACT_ROLES = new Set([
    'optional_analytics',
    'native_state',
    'runtime_attestation',
    'runtime_input',
    'msa_record',
    'log',
    'preprocess',
    'native_manifest',
    'confidence_json',
    'full_data_json',
]);

const artifactDir = (relativePath: string): string => {
    const slash = relativePath.lastIndexOf('/');
    return slash > 0 ? relativePath.slice(0, slash) : '';
};

const isRelevantBioEmu2RunArtifact = (artifact: CmArtifact): boolean =>
    artifact.candidate_id == null
    && artifact.role !== 'authoritative_cif'
    && (BIOEMU2_RUN_LEVEL_ARTIFACT_ROLES.has(artifact.role) || artifact.relative_path.startsWith('native/'));

const bioemu2ArtifactPriority = (artifact: CmArtifact, candidateDir: string): number => {
    const lower = artifact.relative_path.toLowerCase();
    if (candidateDir && artifactDir(artifact.relative_path) === candidateDir) {
        if (lower.endsWith('/physicality.json') || lower === 'physicality.json') return 0;
        if (lower.endsWith('/topology.cif') || lower === 'topology.cif') return 1;
        if (lower.endsWith('.xtc')) return 2;
        return 3;
    }
    if (lower.includes('pairwise') && lower.includes('rmsd')) return 4;
    if (lower.includes('rollout') && lower.includes('rmsd')) return 5;
    if (lower.endsWith('/physicality.json') || lower === 'physicality.json') return 6;
    if (artifact.role === 'runtime_attestation') return 7;
    if (lower.endsWith('/topology.cif') || lower === 'topology.cif') return 8;
    if (lower.endsWith('.xtc')) return 9;
    return 10;
};

const bioemu2ArtifactLabel = (artifact: CmArtifact): string => {
    const lower = artifact.relative_path.toLowerCase();
    if (lower.endsWith('/physicality.json') || lower === 'physicality.json') return 'BioEmu2 physicality report';
    if (lower.includes('pairwise') && lower.includes('rmsd')) return 'BioEmu2 pairwise CA-RMSD matrix';
    if (lower.includes('rollout') && lower.includes('rmsd')) return 'BioEmu2 rollout CA-RMSD series';
    if (lower.endsWith('/topology.cif') || lower === 'topology.cif') return 'BioEmu2 native topology';
    if (lower.endsWith('.xtc')) return 'BioEmu2 native coordinates (.xtc)';
    if (artifact.role === 'runtime_attestation') return 'BioEmu2 runtime attestation';
    if (lower.endsWith('/system.yaml') || lower === 'system.yaml') return 'BioEmu2 system specification';
    if (artifact.role === 'msa_record') return 'BioEmu2 alignment input';
    if (artifact.role === 'native_manifest') return 'BioEmu2 native artifact manifest';
    return `BioEmu2 native ${artifact.role} artifact`;
};

const descriptors = [
    ['plddt', 'pLDDT', 'Native summary, 0–100; Protenix uses the model-atom mean.'],
    ['gpde', 'gPDE', 'Native global predicted distance error, not PAE. Protenix uses contact weighting.'],
    ['ptm', 'pTM', 'Native predicted TM score, 0–1.'],
    ['iptm', 'iPTM', 'Native interface predicted TM score, 0–1.'],
    ['ranking_score', 'Native ranking score', 'Producer ranking, not a calibrated probability; not clamped or comparable across backends.'],
] as const;

export function CandidateNativeConfidence({ requestId, backend, candidate, artifacts, artifactUrl = cmArtifactUrl }: {
    requestId: string;
    backend: string;
    candidate: CmCandidate;
    artifacts: CmArtifact[];
    artifactUrl?: typeof cmArtifactUrl;
}) {
    const [open, setOpen] = useState(false);
    const isBioEmu2 = backend === 'bioemu2_ensemble';
    const candidateArtifacts = artifacts.filter(artifact => {
        if (!isBioEmu2) {
            return artifact.candidate_id === candidate.candidate_id
                && candidate.sidecar_paths.includes(artifact.relative_path);
        }
        if (candidate.sidecar_paths.includes(artifact.relative_path)) {
            return artifact.candidate_id === candidate.candidate_id || artifact.candidate_id == null;
        }
        return artifact.candidate_id === candidate.candidate_id
            && artifact.role !== 'authoritative_cif'
            && artifact.relative_path !== candidate.authoritative_structure_path;
    });
    const candidateArtifactIds = new Set(candidateArtifacts.map(artifact => artifact.artifact_id));
    const candidateDir = artifactDir(candidate.authoritative_structure_path);
    const runLevelBioEmu2Artifacts = isBioEmu2
        ? artifacts
            .filter(artifact => !candidateArtifactIds.has(artifact.artifact_id) && isRelevantBioEmu2RunArtifact(artifact))
            .sort((a, b) => bioemu2ArtifactPriority(a, candidateDir) - bioemu2ArtifactPriority(b, candidateDir)
                || a.relative_path.localeCompare(b.relative_path))
        : [];
    const summaries = candidateArtifacts.filter(artifact => artifact.role === 'confidence_json');
    const summary = summaries.length === 1 ? summaries[0] : null;
    const supported = backend === 'protenix_v2_ensemble' || backend === 'opendde_v2_ensemble' || backend === 'confornets';
    const confidence = useQuery({
        queryKey: ['cm-candidate-native-confidence', requestId, candidate.candidate_id, candidate.authoritative_structure_sha256, summary?.artifact_id],
        queryFn: async () => candidateConfidenceSummary(backend, candidate, (await api.get(artifactUrl(requestId, summary!.artifact_id))).data),
        enabled: open && supported && Boolean(summary),
        retry: false,
        staleTime: Infinity,
    });
    return <details className="rounded-xl border border-slate-800 bg-slate-900/70 p-4" onToggle={event => setOpen(event.currentTarget.open)}>
        <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-sm font-medium text-white">
            <span>Selected candidate · {backend === 'protenix_v2_ensemble' ? 'Protenix native confidence' : backend === 'opendde_v2_ensemble' ? 'OpenDDE v2 native confidence' : isBioEmu2 ? 'BioEmu2 physicality and native artifacts' : backend === 'confornets' ? 'ConforNets native confidence' : 'Imported structure native confidence'}</span>
            {(isBioEmu2 || candidate.physicality) && <CandidatePhysicalityBadge physicality={candidate.physicality} />}
        </summary>
        {open && <div className="mt-3 space-y-3 text-xs text-slate-400">
            <p>Independent saved hypothesis. Sample/run indices and saved optimization steps are not physical time, kinetics, occupancy or population weights.</p>
            <p className="break-all font-mono">{candidate.candidate_id} · coordinates SHA-256 {candidate.authoritative_structure_sha256}</p>
            {backend === 'confornets' && <p>ConforNets reports scalar gPDE and optional saved PDE tensors, not PAE. Its full_data_json role can contain evaluation evidence, not a confidence matrix.</p>}
            {backend === 'protenix_v2_ensemble' && <p>Protenix gPDE is distinct from token-pair PAE. Native full-data and chain fields retain their producer axes and units; no molecular identities are inferred here.</p>}
            {backend === 'opendde_v2_ensemble' && <p>OpenDDE v2 gPDE is distinct from token-pair PAE. Native summary and full-data fields retain their unaltered producer axes, units, and ranking scores; no molecular identities are inferred here.</p>}
            {isBioEmu2 && <>
                <p>BioEmu2 all-atom ensemble candidates report upstream physicality checks rather than predictor pLDDT or PAE confidence. Rejected candidates remain retained for inspection.</p>
                <dl className="grid gap-3 sm:grid-cols-4" data-cm-bioemu2-physicality-detail="true">
                    <div className="rounded-lg border border-slate-800 p-3"><dt>Physicality status</dt><dd className="mt-1 text-white"><CandidatePhysicalityBadge physicality={candidate.physicality} /></dd></div>
                    <div className="rounded-lg border border-slate-800 p-3"><dt>Check mode</dt><dd className="mt-1 font-mono text-white">{candidate.physicality?.mode ?? 'not_recorded'}</dd></div>
                    <div className="rounded-lg border border-slate-800 p-3"><dt>Checked</dt><dd className="mt-1 font-mono text-white">{candidate.physicality ? (candidate.physicality.checked ? 'true' : 'false') : 'false'}</dd></div>
                    <div className="rounded-lg border border-slate-800 p-3"><dt>Reason</dt><dd className="mt-1 break-words font-mono text-white">{candidate.physicality?.reason ?? 'none'}</dd></div>
                </dl>
            </>}
            {!supported && !isBioEmu2 && <p>Imported coordinates do not establish predictor confidence.</p>}
            {supported && !summary && <p>Candidate-bound native confidence summary unavailable{summaries.length > 1 ? ' (ambiguous artifact identity)' : ''}. Coordinate review remains available.</p>}
            {confidence.isLoading && <p>Loading selected candidate confidence…</p>}
            {confidence.isError && <p role="status">Native confidence unavailable: {confidence.error instanceof Error ? confidence.error.message : 'artifact read failed'}. Coordinate review remains available.</p>}
            {confidence.data && <>
                <p>Evidence status: <span className="text-slate-200">{confidence.data.status}</span>{confidence.data.reason && ` · ${confidence.data.reason}`}</p>
                <dl className="grid gap-3 sm:grid-cols-3">{descriptors.map(([key, label, note]) => {
                    const value = confidence.data.metrics[key];
                    return <div key={key} className="rounded-lg border border-slate-800 p-3" title={note}><dt>{label}</dt><dd className="mt-1 font-mono text-white">{typeof value === 'number' && Number.isFinite(value) ? String(value) : 'Unavailable'}</dd><p className="mt-1 text-[10px]">{note}</p></div>;
                })}</dl>
                <details><summary className="cursor-pointer">Native summary fields (unaltered units and producer indices)</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words">{JSON.stringify(confidence.data.metrics, null, 2)}</pre></details>
            </>}
            <div className="space-y-2" data-cm-candidate-sidecars="true">{candidateArtifacts.filter(artifact => isBioEmu2 || ['confidence_json', 'full_data_json'].includes(artifact.role)).map(artifact => <a key={artifact.artifact_id} href={artifactUrl(requestId, artifact.artifact_id)} className="block break-all text-orange-300">
                {artifact.role === 'confidence_json' ? 'Native confidence summary' : artifact.role === 'full_data_json' ? (backend === 'confornets' ? 'Native evaluation sidecar (not PAE)' : 'Native full-data sidecar (producer axes)') : isBioEmu2 ? bioemu2ArtifactLabel(artifact) : `Native ${artifact.role} sidecar`} · {artifact.relative_path}
                <span className="block text-[10px] text-slate-500">SHA-256 {artifact.sha256} · {artifact.bytes} bytes</span>
            </a>)}</div>
            {isBioEmu2 && runLevelBioEmu2Artifacts.length > 0 && (
                <div className="space-y-2 border-t border-slate-800 pt-3" data-cm-bioemu2-run-artifacts="true">
                    <div className="text-[11px] font-medium text-slate-300">Run-level BioEmu2 native artifacts</div>
                    {runLevelBioEmu2Artifacts.map(artifact => (
                        <a key={artifact.artifact_id} href={artifactUrl(requestId, artifact.artifact_id)} className="block break-all text-orange-300">
                            {bioemu2ArtifactLabel(artifact)} · {artifact.relative_path}
                            <span className="block text-[10px] text-slate-500">SHA-256 {artifact.sha256} · {artifact.bytes} bytes</span>
                        </a>
                    ))}
                </div>
            )}
            {isBioEmu2 && candidateArtifacts.length === 0 && runLevelBioEmu2Artifacts.length === 0 && (
                <p className="text-slate-500">No BioEmu2 native sidecar or run-level artifacts were published for this candidate.</p>
            )}
        </div>}
    </details>;
}
