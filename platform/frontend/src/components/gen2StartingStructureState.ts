import { parseMolecularDynamicsSourceRef, type MolecularDynamicsStartingStructureRef } from './molecularDynamicsUiState.js';
import { mountedApplicationBase, sourceResultReturn } from '../lib/sourceResultReturn.js';

export const MD_HANDOFF_DRAFT_PREFIX = 'bms.md.gen2.draft.v1:';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

const requireUuid = (value: string, label: string): string => {
    if (!UUID_RE.test(value)) throw new Error(`Invalid Molecular Dynamics handoff route: ${label} must be one UUID.`);
    return value;
};

export interface MolecularDynamicsHandoffRoute {
    sourceSequenceId: string | null;
    draftId: string | null;
    sourcePredictionJobId: string | null;
    sourceDesignId: string | null;
    sourceCmRequestId?: string | null;
    sourceCmCandidateId?: string | null;
    sourceCmLabel?: string | null;
    returnTemplate: 'molecular_dynamics' | null;
    sourceRef?: MolecularDynamicsStartingStructureRef | null;
    returnTo?: string | null;
}

export interface MolecularDynamicsHandoffUserSequence {
    id: string;
    name: string;
    sequence: string;
    description: string | null;
    length: number;
    organism: string | null;
    uniprot_id: string | null;
    ncbi_id: string | null;
    is_preset: boolean;
    created_at: string;
    updated_at: string | null;
}

export const parseMolecularDynamicsHandoffUserSequence = (
    value: unknown,
    expectedSequenceId?: string,
): MolecularDynamicsHandoffUserSequence => {
    if (expectedSequenceId) requireUuid(expectedSequenceId, 'source_sequence_id');
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('The selected saved sequence response is invalid.');
    const record = value as Record<string, unknown>;
    const expectedKeys = ['id', 'name', 'sequence', 'description', 'length', 'organism', 'uniprot_id', 'ncbi_id', 'is_preset', 'created_at', 'updated_at'].sort();
    const actualKeys = Object.keys(record).sort();
    if (actualKeys.length !== expectedKeys.length || actualKeys.some((key, index) => key !== expectedKeys[index])) {
        throw new Error('The selected saved sequence response is invalid.');
    }
    const nullableStrings = ['description', 'organism', 'uniprot_id', 'ncbi_id', 'updated_at'];
    if (typeof record.id !== 'string' || !UUID_RE.test(record.id) || (expectedSequenceId && record.id !== expectedSequenceId)
        || typeof record.name !== 'string' || !record.name.trim()
        || typeof record.sequence !== 'string' || !record.sequence.trim() || /\s/.test(record.sequence)
        || typeof record.length !== 'number' || !Number.isInteger(record.length) || record.length !== record.sequence.length
        || typeof record.is_preset !== 'boolean' || typeof record.created_at !== 'string' || !record.created_at
        || nullableStrings.some((key) => record[key] !== null && typeof record[key] !== 'string')) {
        throw new Error('The selected saved sequence response is invalid.');
    }
    return value as MolecularDynamicsHandoffUserSequence;
};

export const parseMolecularDynamicsHandoffUserSequencePage = (
    value: unknown,
): MolecularDynamicsHandoffUserSequence[] => {
    if (!Array.isArray(value)) throw new Error('The selected saved sequence list response is invalid.');
    return value.map((entry) => parseMolecularDynamicsHandoffUserSequence(entry));
};

export const buildMolecularDynamicsPredictionRoute = (sequenceId: string, draftId: string): string => {
    requireUuid(sequenceId, 'source_sequence_id');
    requireUuid(draftId, 'md_draft_id');
    return `/submit?template=structure_prediction&source_sequence_id=${sequenceId}&return_template=molecular_dynamics&md_draft_id=${draftId}`;
};

export const buildMolecularDynamicsPredictionReturnRoute = (draftId: string, jobResponse: unknown): string => {
    requireUuid(draftId, 'md_draft_id');
    if (!jobResponse || typeof jobResponse !== 'object' || Array.isArray(jobResponse)) {
        throw new Error('The canonical Structure Prediction Job response is invalid.');
    }
    const keys = Object.keys(jobResponse as Record<string, unknown>);
    const id = (jobResponse as Record<string, unknown>).id;
    if (!keys.includes('id') || typeof id !== 'string' || !UUID_RE.test(id)) {
        throw new Error('The canonical Structure Prediction Job response has no valid Job ID.');
    }
    return `/submit?template=molecular_dynamics&md_draft_id=${draftId}&source_prediction_job_id=${id}`;
};

export const buildResultsViewerMolecularDynamicsRoute = (jobId: string, designId: string | null, options?: { sourceRef?: MolecularDynamicsStartingStructureRef; returnTo?: string }): string => {
    requireUuid(jobId, 'source_prediction_job_id');
    if (designId) requireUuid(designId, 'source_design_id');
    const params = new URLSearchParams({ template: 'molecular_dynamics', source_prediction_job_id: jobId });
    if (designId) params.set('source_design_id', designId);
    if (options?.sourceRef) params.set('source_ref', JSON.stringify(parseMolecularDynamicsSourceRef(options.sourceRef, 'MD route')));
    if (options?.returnTo) params.set('return_to', requireMolecularDynamicsReturn(options.returnTo));
    return `/submit?${params}`;
};

const RELATIVE_RETURN_RE = /^\/[^/\\\s?#][^\\\s?#]*(?:[?#][^\\\r\n]*)?$/;

export const sanitizeRelativeReturnTo = (
    raw: string | null | undefined,
    baseUrl = mountedApplicationBase(),
): string | null => {
    if (typeof raw !== 'string') return null;
    const trimmed = raw.trim();
    if (!trimmed || /[\r\n\\]/.test(trimmed)) return null;
    const base = (baseUrl || '/').replace(/\/+$/, '');
    const route = base && trimmed.startsWith(`${base}/`) ? trimmed.slice(base.length) : trimmed;
    if (!RELATIVE_RETURN_RE.test(route)) return null;
    try {
        const parsed = new URL(route, 'https://bms.local');
        if (parsed.origin !== 'https://bms.local' || !parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) {
            return null;
        }
        return `${parsed.pathname}${parsed.search}${parsed.hash}`;
    } catch {
        return null;
    }
};

export const buildMolecularDynamicsCmCandidateRoute = (
    requestId: string,
    candidateId: string,
    options?: { returnTo?: string | null; label?: string | null },
): string => {
    requireUuid(requestId, 'source_cm_request_id');
    const normalizedCandidateId = candidateId.trim();
    if (!normalizedCandidateId || normalizedCandidateId.length > 256) {
        throw new Error('Invalid Molecular Dynamics handoff route: source_cm_candidate_id is required.');
    }
    const params = new URLSearchParams({
        template: 'molecular_dynamics',
        source_cm_request_id: requestId,
        source_cm_candidate_id: normalizedCandidateId,
    });
    const trimmedLabel = options?.label?.trim().slice(0, 180);
    if (trimmedLabel) params.set('source_cm_label', trimmedLabel);
    const safeReturnTo = sanitizeRelativeReturnTo(options?.returnTo);
    if (safeReturnTo) params.set('return_to', safeReturnTo);
    return `/submit?${params}`;
};

export const requireMolecularDynamicsReturn = (raw: string, baseUrl = mountedApplicationBase()): string => {
    // Same local Designs return policy as ResultsViewer, stripping mounted router basename.
    const route = sourceResultReturn(raw, baseUrl);
    if (!route) throw new Error('Invalid Molecular Dynamics return route.');
    return route;
};

export const parseMolecularDynamicsHandoffRoute = (search: string): MolecularDynamicsHandoffRoute => {
    const query = search.startsWith('?') ? search.slice(1) : search;
    const params = new URLSearchParams(query);
    const controlled = ['source_sequence_id', 'return_template', 'md_draft_id', 'source_prediction_job_id', 'source_design_id', 'source_cm_request_id', 'source_cm_candidate_id', 'source_cm_label', 'source_ref', 'return_to', 'md_operation_id'] as const;
    for (const key of params.keys()) {
        if (/^(source_|return_|md_)/.test(key) && !controlled.includes(key as typeof controlled[number])) {
            throw new Error(`Invalid Molecular Dynamics handoff route: unknown ${key}.`);
        }
    }
    for (const key of controlled) {
        if (params.getAll(key).length > 1) throw new Error(`Invalid Molecular Dynamics handoff route: duplicate ${key}.`);
    }
    const value = (key: typeof controlled[number]) => params.get(key);
    const sourceSequenceId = value('source_sequence_id');
    const draftId = value('md_draft_id');
    const sourcePredictionJobId = value('source_prediction_job_id');
    const sourceDesignId = value('source_design_id');
    const sourceCmRequestId = value('source_cm_request_id');
    const rawCmCandidateId = value('source_cm_candidate_id');
    const sourceCmCandidateId = rawCmCandidateId !== null ? rawCmCandidateId.trim() : null;
    const rawCmLabel = value('source_cm_label');
    const sourceCmLabel = rawCmLabel !== null ? rawCmLabel.trim().slice(0, 180) || null : null;
    const rawReturnTemplate = value('return_template');
    if (sourceSequenceId) requireUuid(sourceSequenceId, 'source_sequence_id');
    if (draftId) requireUuid(draftId, 'md_draft_id');
    if (value('md_operation_id')) requireUuid(value('md_operation_id')!, 'md_operation_id');
    if (sourcePredictionJobId) requireUuid(sourcePredictionJobId, 'source_prediction_job_id');
    if (sourceDesignId) requireUuid(sourceDesignId, 'source_design_id');
    if (sourceCmRequestId) requireUuid(sourceCmRequestId, 'source_cm_request_id');
    if (Boolean(sourceCmRequestId) !== Boolean(sourceCmCandidateId)) {
        throw new Error('Invalid Molecular Dynamics handoff route: incomplete Conformational Mapping candidate handoff.');
    }
    if (sourceCmCandidateId && sourceCmCandidateId.length > 256) {
        throw new Error('Invalid Molecular Dynamics handoff route: source_cm_candidate_id is too long.');
    }
    if (sourceCmLabel && !sourceCmRequestId) {
        throw new Error('Invalid Molecular Dynamics handoff route: source_cm_label requires a Conformational Mapping candidate.');
    }
    if (rawReturnTemplate && rawReturnTemplate !== 'molecular_dynamics') {
        throw new Error('Invalid Molecular Dynamics handoff route: unknown return_template.');
    }
    if (sourceSequenceId && (!draftId || rawReturnTemplate !== 'molecular_dynamics')) {
        throw new Error('Invalid Molecular Dynamics handoff route: incomplete Structure Prediction return contract.');
    }
    if (rawReturnTemplate === 'molecular_dynamics' && (!sourceSequenceId || !draftId)) {
        throw new Error('Invalid Molecular Dynamics handoff route: incomplete Structure Prediction return contract.');
    }
    const rawReturnTo = value('return_to');
    let validatedReturnTo: string | undefined;
    if (rawReturnTo) {
        if (sourceCmRequestId) {
            const safe = sanitizeRelativeReturnTo(rawReturnTo);
            if (!safe) throw new Error('Invalid Molecular Dynamics return route.');
            validatedReturnTo = safe;
        } else {
            validatedReturnTo = requireMolecularDynamicsReturn(rawReturnTo);
        }
    }
    return {
        sourceSequenceId,
        draftId,
        sourcePredictionJobId,
        sourceDesignId,
        ...(sourceCmRequestId ? { sourceCmRequestId } : {}),
        ...(sourceCmCandidateId ? { sourceCmCandidateId } : {}),
        ...(sourceCmLabel ? { sourceCmLabel } : {}),
        ...(value('source_ref') ? { sourceRef: parseMolecularDynamicsSourceRef(JSON.parse(value('source_ref')!), 'MD route') } : {}),
        ...(validatedReturnTo ? { returnTo: validatedReturnTo } : {}),
        returnTemplate: rawReturnTemplate as 'molecular_dynamics' | null,
    };
};

export const buildMolecularDynamicsHandoffInitialValues = (
    route: MolecularDynamicsHandoffRoute,
    savedDraft: Record<string, unknown> | null,
): Record<string, unknown> => {
    const result: Record<string, unknown> = {};
    if (savedDraft?.form && typeof savedDraft.form === 'object' && !Array.isArray(savedDraft.form)) {
        const safeForm = { ...(savedDraft.form as Record<string, unknown>) };
        for (const forbidden of ['structurePath', 'coordinatesPath', 'topologyPath', 'structure_bytes', 'managed_path']) {
            delete safeForm[forbidden];
        }
        result.md_form = safeForm;
    }
    const selectedProfileId = savedDraft?.selectedProfileId;
    const selectedProfileDigest = savedDraft?.selectedProfileDigest;
    if (typeof selectedProfileId === 'string' && selectedProfileId.length > 0 && selectedProfileId.length <= 128
        && typeof selectedProfileDigest === 'string' && /^[0-9a-f]{64}$/.test(selectedProfileDigest)) {
        result.intent = {
            chemistry_profile_id: selectedProfileId,
            chemistry_profile_sha256: selectedProfileDigest,
        };
    }
    // Destination belongs to MD, never to the predictor's source/stage context.
    if (typeof savedDraft?.destinationLaunchContextId === 'string') {
        result.md_destination_launch_context_id = savedDraft.destinationLaunchContextId;
    }
    for (const key of ['execution_target_id', 'execution_policy', 'complex_components', 'primary_chain_id']) {
        if (savedDraft && Object.hasOwn(savedDraft, key)) result[key] = savedDraft[key];
    }
    if (savedDraft?.return_to != null) {
        if (route.sourceCmRequestId) {
            const safe = sanitizeRelativeReturnTo(String(savedDraft.return_to));
            if (!safe) throw new Error('Invalid Molecular Dynamics return route.');
            result.md_return_to = safe;
        } else {
            result.md_return_to = requireMolecularDynamicsReturn(String(savedDraft.return_to));
        }
    }
    if (savedDraft?.sequenceSnapshot) {
        result.md_sequence_snapshot = parseMolecularDynamicsHandoffUserSequence(savedDraft.sequenceSnapshot);
        result.md_sequence_source = savedDraft.sequenceSource;
        if (!route.sourcePredictionJobId && !route.sourceDesignId && !route.sourceCmRequestId) result.md_source_mode = 'prediction';
    }
    // Cancel/back restores source; successful prediction must use its new document.
    if (!route.sourcePredictionJobId && !route.sourceDesignId && !route.sourceCmRequestId && savedDraft?.source_ref) {
        result.source_ref = parseMolecularDynamicsSourceRef(savedDraft.source_ref, 'Saved MD draft');
    }
    if (route.sourcePredictionJobId) result.source_prediction_job_id = route.sourcePredictionJobId;
    if (route.sourceDesignId) result.source_design_id = route.sourceDesignId;
    if (route.sourceCmRequestId && route.sourceCmCandidateId) {
        result.source_cm_request_id = route.sourceCmRequestId;
        result.source_cm_candidate_id = route.sourceCmCandidateId;
        if (route.sourceCmLabel) result.source_cm_label = route.sourceCmLabel;
        if (!route.sourceRef) {
            result.source_ref = {
                kind: 'cm_candidate',
                id: route.sourceCmRequestId,
                cm_candidate_id: route.sourceCmCandidateId,
            };
        }
    }
    if (route.sourceRef) result.source_ref = route.sourceRef;
    if (route.returnTo) result.md_return_to = route.returnTo;
    return result;
};

export const storeMolecularDynamicsDraft = (
    storage: Pick<Storage, 'setItem'>,
    draftId: string,
    draft: Record<string, unknown>,
): void => {
    requireUuid(draftId, 'md_draft_id');
    const safeDraft = { ...draft };
    for (const forbidden of ['structurePath', 'coordinatesPath', 'topologyPath', 'structure_bytes', 'managed_path']) {
        delete safeDraft[forbidden];
    }
    storage.setItem(`${MD_HANDOFF_DRAFT_PREFIX}${draftId}`, JSON.stringify(safeDraft));
};

export const loadMolecularDynamicsDraft = (
    storage: Pick<Storage, 'getItem'>,
    draftId: string,
): Record<string, unknown> | null => {
    requireUuid(draftId, 'md_draft_id');
    const raw = storage.getItem(`${MD_HANDOFF_DRAFT_PREFIX}${draftId}`);
    if (!raw) return null;
    try {
        const parsed: unknown = JSON.parse(raw);
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
            ? parsed as Record<string, unknown>
            : null;
    } catch {
        return null;
    }
};
