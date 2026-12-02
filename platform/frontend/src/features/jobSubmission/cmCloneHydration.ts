import { api } from '../../lib/api';
import { normalizeResultPolicy, type ExecutionPolicy } from '../../lib/executionPolicy';
import type { CmStatus } from '../../components/conformationalMapping/conformationalMappingApi';

const asRecord = (value: unknown): Record<string, unknown> | null =>
    value !== null && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : null;

const nonEmptyString = (value: unknown): string | null =>
    typeof value === 'string' && value.trim() ? value.trim() : null;

const hasOwn = (obj: Record<string, unknown>, key: string): boolean =>
    Object.prototype.hasOwnProperty.call(obj, key);

const CM_SCIENTIFIC_KEYS = [
    'ordered_seeds', 'bioemu2', 'confornets', 'opendde', 'feature_policy',
    'registered_snapshot_id', 'protenix_snapshot_id', 'opendde_snapshot_id',
    'bioemu2_snapshot_id', 'registered_sequence_id', 'registered_artifact_ids',
    'registered_x0_artifact_ids',
] as const;

const looksLikeAdmittedCmRequest = (value: Record<string, unknown> | null): boolean =>
    Boolean(value && typeof value.backend === 'string' && CM_SCIENTIFIC_KEYS.some((key) => hasOwn(value, key)));

const extractAdmittedRequest = (container: Record<string, unknown> | null): Record<string, unknown> | null => {
    if (!container) return null;
    for (const key of ['cm_admitted_request', 'request', 'submitted_request', 'request_json']) {
        const candidate = asRecord(container[key]);
        if (candidate && Object.keys(candidate).length > 0) return candidate;
    }
    return looksLikeAdmittedCmRequest(container) ? container : null;
};

const extractStagedSourceId = (stagedPath: unknown): string | null => {
    const text = nonEmptyString(stagedPath);
    if (!text) return null;
    const last = text.split('/').pop() || '';
    if (!last) return null;
    const dot = last.lastIndexOf('.');
    const stem = dot > 0 ? last.slice(0, dot) : last;
    return stem.trim() || null;
};

export const extractCmRequestIdFromClone = (rawData: unknown): string | null => {
    const root = asRecord(rawData);
    if (!root) return null;
    const params = asRecord(root.params);
    return nonEmptyString(root.request_id)
        ?? nonEmptyString(params?.cm_request_id)
        ?? nonEmptyString(params?.request_id)
        ?? nonEmptyString(root.source_job_id);
};

export const hasEmbeddedCmRequestAuthority = (rawData: unknown): boolean => {
    const root = asRecord(rawData);
    if (!root) return false;
    const status = asRecord(root.cm_admitted_status);
    if (extractAdmittedRequest(status)) return true;
    if (extractAdmittedRequest(root)) return true;
    return Boolean(extractAdmittedRequest(asRecord(root.params)));
};

export const buildConformationalMappingCloneInitialValues = (
    rawData: unknown,
    fetchedStatus?: unknown,
): Record<string, unknown> => {
    const root = asRecord(rawData) ?? {};
    const params = asRecord(root.params) ?? {};
    const status = asRecord(fetchedStatus) ?? asRecord(root.cm_admitted_status);
    const admitted = extractAdmittedRequest(status)
        ?? extractAdmittedRequest(root)
        ?? extractAdmittedRequest(params)
        ?? {};
    const runRecord = asRecord(admitted.run_record) ?? asRecord(status?.run_record);
    const selectedInput = asRecord(runRecord?.selected_input);

    const backend = nonEmptyString(admitted.backend)
        ?? nonEmptyString(status?.backend)
        ?? nonEmptyString(params.backend);
    const cloneName = nonEmptyString(root.name)
        ?? nonEmptyString(admitted.name)
        ?? nonEmptyString(runRecord?.name)
        ?? 'Conformational mapping';
    const notes = typeof admitted.notes === 'string'
        ? admitted.notes
        : typeof runRecord?.notes === 'string'
            ? runRecord.notes
            : typeof params.notes === 'string'
                ? params.notes
                : '';

    const result: Record<string, unknown> = {
        _cmAuthoritative: true,
        name: cloneName,
        notes,
    };
    if (backend) result.backend = backend;
    if (Array.isArray(admitted.ordered_seeds)) result.ordered_seeds = [...admitted.ordered_seeds];
    if (typeof admitted.samples_per_seed === 'number' && Number.isFinite(admitted.samples_per_seed)) {
        result.samples_per_seed = admitted.samples_per_seed;
    }
    if (asRecord(admitted.feature_policy)) result.feature_policy = structuredClone(admitted.feature_policy);
    if (asRecord(admitted.runtime_policy)) result.runtime_policy = structuredClone(admitted.runtime_policy);
    if (typeof admitted.frustratometer_requiredness === 'string') {
        result.frustratometer_requiredness = admitted.frustratometer_requiredness;
    } else if (typeof params.run_frustratometer === 'boolean') {
        result.frustratometer_requiredness = params.run_frustratometer ? 'required' : 'disabled';
    }
    if (asRecord(admitted.frustratometer_selection)) {
        result.frustratometer_selection = structuredClone(admitted.frustratometer_selection);
    }
    if (asRecord(admitted.frustratometer_settings)) {
        result.frustratometer_settings = structuredClone(admitted.frustratometer_settings);
    }
    if (asRecord(admitted.state_landscape_comparison)) {
        result.state_landscape_comparison = structuredClone(admitted.state_landscape_comparison);
    }

    const snapshotId = nonEmptyString(admitted.registered_snapshot_id)
        ?? nonEmptyString(admitted.protenix_snapshot_id)
        ?? nonEmptyString(admitted.opendde_snapshot_id)
        ?? nonEmptyString(admitted.bioemu2_snapshot_id)
        ?? (selectedInput?.source_kind === 'complex_snapshot' ? nonEmptyString(selectedInput.source_id) : null);
    if (snapshotId) result.registered_snapshot_id = snapshotId;

    const sequenceId = nonEmptyString(admitted.registered_sequence_id)
        ?? (selectedInput?.source_kind === 'protein_sequence' ? nonEmptyString(selectedInput.source_id) : null);
    if (sequenceId) result.registered_sequence_id = sequenceId;

    if (Array.isArray(admitted.registered_artifact_ids)) {
        result.registered_artifact_ids = admitted.registered_artifact_ids.filter((item): item is string => typeof item === 'string');
    } else if (backend === 'external_import' && nonEmptyString(selectedInput?.source_id)) {
        result.registered_artifact_ids = [nonEmptyString(selectedInput?.source_id)!];
    }

    const rawBioemu2 = asRecord(admitted.bioemu2);
    if (rawBioemu2) {
        const bioemu2Copy = structuredClone(rawBioemu2);
        const prop = asRecord(bioemu2Copy.propagation);
        let extractedX0: string[] = [];
        if (prop && Array.isArray(prop.x0_sources)) {
            extractedX0 = prop.x0_sources.flatMap((entry) => {
                const rec = asRecord(entry);
                const sid = nonEmptyString(rec?.source_id);
                return sid ? [sid] : [];
            });
            delete prop.x0_sources;
        }
        result.bioemu2 = bioemu2Copy;
        if (Array.isArray(admitted.registered_x0_artifact_ids)) {
            result.registered_x0_artifact_ids = admitted.registered_x0_artifact_ids.filter((item): item is string => typeof item === 'string');
        } else if (extractedX0.length > 0) {
            result.registered_x0_artifact_ids = extractedX0;
        }
    } else if (Array.isArray(admitted.registered_x0_artifact_ids)) {
        result.registered_x0_artifact_ids = admitted.registered_x0_artifact_ids.filter((item): item is string => typeof item === 'string');
    }

    if (asRecord(admitted.opendde)) result.opendde = structuredClone(admitted.opendde);

    const rawConfornets = asRecord(admitted.confornets);
    if (rawConfornets) {
        result.confornets = structuredClone(rawConfornets);
        const ckptId = nonEmptyString(admitted.registered_checkpoint_id)
            ?? extractStagedSourceId(asRecord(rawConfornets.checkpoint)?.path);
        if (ckptId) result.registered_checkpoint_id = ckptId;
        const cfgId = nonEmptyString(admitted.registered_config_id)
            ?? extractStagedSourceId(asRecord(rawConfornets.config)?.path);
        if (cfgId) result.registered_config_id = cfgId;
        const transferId = nonEmptyString(admitted.registered_transfer_id)
            ?? extractStagedSourceId(asRecord(rawConfornets.transfer_source)?.staged_path);
        if (transferId) result.registered_transfer_id = transferId;
        if (Array.isArray(admitted.registered_reference_ids)) {
            result.registered_reference_ids = admitted.registered_reference_ids.filter((item): item is string => typeof item === 'string');
        } else if (Array.isArray(rawConfornets.references)) {
            const refIds = rawConfornets.references.flatMap((entry) => {
                const sid = nonEmptyString(asRecord(entry)?.reference_id);
                return sid ? [sid] : [];
            });
            if (refIds.length > 0) result.registered_reference_ids = refIds;
        }
    }

    const targetSource = hasOwn(root, 'execution_target_id')
        ? root
        : status && hasOwn(status, 'execution_target_id')
            ? status
            : hasOwn(admitted, 'execution_target_id')
                ? admitted
                : null;
    result.execution_target_id = targetSource ? (nonEmptyString(targetSource.execution_target_id) ?? null) : null;

    const policySource = asRecord(root.execution_policy)
        ?? asRecord(status?.execution_policy)
        ?? asRecord(admitted.execution_policy);
    const executionPolicy: ExecutionPolicy = {
        remote_result_policy: normalizeResultPolicy(
            policySource?.remote_result_policy ?? params.remote_result_policy,
        ),
    };
    result.execution_policy = executionPolicy;

    if (typeof root.cm_clone_error === 'string' && root.cm_clone_error.trim()) {
        result.cm_clone_error = root.cm_clone_error;
    }
    return result;
};

export const resolveConformationalMappingCloneData = async (
    rawData: Record<string, unknown>,
): Promise<Record<string, unknown>> => {
    if (rawData.model_id !== 'conformational_mapping' || hasEmbeddedCmRequestAuthority(rawData)) {
        return rawData;
    }
    const requestId = extractCmRequestIdFromClone(rawData);
    if (!requestId) {
        return {
            ...rawData,
            cm_clone_error: 'Unable to determine the conformational-mapping request ID for editable clone.',
        };
    }
    if (!api || typeof api.get !== 'function') {
        return rawData;
    }
    try {
        const response = await api.get<CmStatus>(`/api/conformational-mapping/requests/${encodeURIComponent(requestId)}`);
        return {
            ...rawData,
            cm_admitted_status: response?.data ?? null,
        };
    } catch {
        return {
            ...rawData,
            cm_clone_error: `Could not load the admitted conformational-mapping request (${requestId}) for editable clone.`,
        };
    }
};
