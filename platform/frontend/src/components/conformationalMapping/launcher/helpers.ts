import type {
    CmBackend,
    CmBioEmu2Contact,
    CmBioEmu2PropagationMode,
    CmBioEmu2SamplingKind,
    CmReusableRun,
    CmSource,
    CmTask,
} from '../conformationalMappingApi';
import {
    hydrateFrustratometerSettings,
    type FrustratometerMode,
    type FrustratometerSettings,
} from '../../../lib/frustratometerApi';
import {
    BIOEMU2_CHAIN_ID_RE,
    BIOEMU2_CONTACT_MAX_MAX_DISTANCE,
    BIOEMU2_CONTACT_MIN_MAX_DISTANCE,
    type BioEmu2ContactDraft,
    type CmSourceIdentityContext,
} from './types';

export const enforceCmFrustratometerSettings = (
    raw: Partial<FrustratometerSettings> | Record<string, unknown> | null | undefined,
): FrustratometerSettings => {
    const hydrated = hydrateFrustratometerSettings(raw);
    const modes: FrustratometerMode[] = hydrated.modes.includes('singleresidue')
        ? hydrated.modes
        : ['singleresidue', ...hydrated.modes];
    return {
        ...hydrated,
        modes,
        singleresidue_scan: true,
    };
};

export const toBioEmu2ContactDrafts = (raw: unknown): BioEmu2ContactDraft[] => {
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((entry, idx) => {
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
        const item = entry as Record<string, unknown>;
        const minRaw = item.min_distance_angstrom;
        return [{
            id: typeof item.id === 'string' && item.id ? item.id : `contact-${idx + 1}`,
            chain_a: item.chain_a == null ? '' : String(item.chain_a),
            residue_a: item.residue_a == null ? '' : String(item.residue_a),
            chain_b: item.chain_b == null ? '' : String(item.chain_b),
            residue_b: item.residue_b == null ? '' : String(item.residue_b),
            max_distance_angstrom: item.max_distance_angstrom == null ? '' : String(item.max_distance_angstrom),
            min_distance_angstrom: minRaw == null || minRaw === '' || minRaw === 0 || minRaw === '0' ? '' : String(minRaw),
        }];
    });
};

export const parseBioEmu2Contacts = (drafts: BioEmu2ContactDraft[]): {
    contacts: CmBioEmu2Contact[];
    errors: string[];
    rowErrors: Record<string, string[]>;
} => {
    const contacts: CmBioEmu2Contact[] = [];
    const errors: string[] = [];
    const rowErrors: Record<string, string[]> = {};
    if (drafts.length > 512) {
        errors.push('BioEmu2 contact conditioning cannot exceed 512 constraints.');
    }
    drafts.forEach((row, idx) => {
        const label = `Contact ${idx + 1}`;
        const currentRowErrors: string[] = [];
        const chainA = row.chain_a.trim();
        const chainB = row.chain_b.trim();
        if (!BIOEMU2_CHAIN_ID_RE.test(chainA) || !BIOEMU2_CHAIN_ID_RE.test(chainB)) {
            currentRowErrors.push(`${label} requires valid chain_a and chain_b identifiers.`);
        }
        const resAStr = row.residue_a.trim();
        const resBStr = row.residue_b.trim();
        const resA = /^[0-9]+$/.test(resAStr) ? Number(resAStr) : Number.NaN;
        const resB = /^[0-9]+$/.test(resBStr) ? Number(resBStr) : Number.NaN;
        if (!Number.isInteger(resA) || resA < 1 || !Number.isInteger(resB) || resB < 1) {
            currentRowErrors.push(`${label} requires positive integer residue_a and residue_b.`);
        }
        const maxStr = row.max_distance_angstrom.trim();
        const maxD = maxStr === '' ? Number.NaN : Number(maxStr);
        if (!Number.isFinite(maxD) || maxD < BIOEMU2_CONTACT_MIN_MAX_DISTANCE || maxD > BIOEMU2_CONTACT_MAX_MAX_DISTANCE) {
            currentRowErrors.push(`${label} max distance must be between ${BIOEMU2_CONTACT_MIN_MAX_DISTANCE.toFixed(1)} and ${BIOEMU2_CONTACT_MAX_MAX_DISTANCE.toFixed(1)} Å.`);
        }
        const minStr = row.min_distance_angstrom.trim();
        if (minStr !== '') {
            const minD = Number(minStr);
            if (!Number.isFinite(minD) || minD < 0) {
                currentRowErrors.push(`${label} min distance is not supported by BioEmu2; omit it or set 0.`);
            } else if (minD > 0) {
                currentRowErrors.push(`${label} positive min distance is not supported by BioEmu2 Contact; omit min_distance_angstrom or set 0.`);
            }
        }
        if (currentRowErrors.length > 0) {
            rowErrors[row.id] = currentRowErrors;
            errors.push(...currentRowErrors);
            return;
        }
        contacts.push({
            chain_a: chainA,
            residue_a: resA,
            chain_b: chainB,
            residue_b: resB,
            max_distance_angstrom: maxD,
        });
    });
    return { contacts, errors, rowErrors };
};

export const serializeBioEmu2ContactDrafts = (drafts: BioEmu2ContactDraft[]): Array<Record<string, unknown>> =>
    drafts.map((row) => {
        const resAStr = row.residue_a.trim();
        const resBStr = row.residue_b.trim();
        const maxStr = row.max_distance_angstrom.trim();
        const minStr = row.min_distance_angstrom.trim();
        const resA = /^[0-9]+$/.test(resAStr) ? Number(resAStr) : resAStr;
        const resB = /^[0-9]+$/.test(resBStr) ? Number(resBStr) : resBStr;
        const maxNum = maxStr === '' ? Number.NaN : Number(maxStr);
        const maxValue = Number.isFinite(maxNum) ? maxNum : maxStr;
        const entry: Record<string, unknown> = {
            chain_a: row.chain_a.trim(),
            residue_a: resA,
            chain_b: row.chain_b.trim(),
            residue_b: resB,
            max_distance_angstrom: maxValue,
        };
        if (minStr !== '' && minStr !== '0') {
            const minNum = Number(minStr);
            if (Number.isFinite(minNum)) {
                if (minNum !== 0) entry.min_distance_angstrom = minNum;
            } else {
                entry.min_distance_angstrom = minStr;
            }
        }
        return entry;
    });

export const asObject = (value: unknown): Record<string, unknown> | null =>
    value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;

export const asStringArray = (value: unknown): string[] =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];

export const finite = (value: unknown, fallback: number): number =>
    typeof value === 'number' && Number.isFinite(value) ? value : fallback;

export const sourceLabel = (source: CmSource): string =>
    `${source.source_id} · ${(source.bytes / 1024).toFixed(1)} KiB · ${source.sha256.slice(0, 12)}`;

export const x0SourceOptionLabel = (source: CmSource): string => {
    const receiptPayload = asObject(source.authority_receipt?.payload);
    const candidateId = typeof receiptPayload?.candidate_id === 'string' && receiptPayload.candidate_id.trim()
        ? receiptPayload.candidate_id.trim()
        : null;
    const origin = source.source_kind === 'structure_artifact'
        ? (candidateId ? `prior CM candidate ${candidateId}` : 'prior run artifact')
        : 'uploaded mmCIF';
    return `${sourceLabel(source)} · ${origin}`;
};

export const metadataText = (value: unknown): string => {
    if (Array.isArray(value)) return value.map((item) => metadataText(item)).join(', ');
    if (value == null || value === '') return '—';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
};

export const sourceIdentityContext = (source: CmSource): CmSourceIdentityContext | null => {
    const receipt = source.authority_receipt;
    if (!receipt
        || receipt.schema_name !== 'cm_source_authority_receipt'
        || receipt.schema_version !== 1
        || receipt.source_id !== source.source_id
        || receipt.source_kind !== source.source_kind
        || receipt.content_sha256 !== source.sha256
        || !/^[0-9a-f]{64}$/.test(receipt.content_sha256)
        || !/^[0-9a-f]{64}$/.test(receipt.receipt_sha256)) return null;
    const payload = asObject(receipt.payload);
    if (!payload) return null;
    const selection = asObject(payload.selection);
    if (receipt.authority_kind === 'rcsb_download') {
        if (source.source_kind !== 'structure_upload'
            || payload.provider !== 'RCSB'
            || typeof payload.accession !== 'string'
            || !/^[A-Z0-9]{4}$/.test(payload.accession)
            || !selection
            || selection.accession !== payload.accession) return null;
    }
    const scopes = selection ? [selection, payload] : [payload];
    const pick = (...keys: string[]): unknown => {
        for (const scope of scopes) {
            for (const key of keys) {
                if (scope[key] != null && scope[key] !== '') return scope[key];
            }
        }
        return undefined;
    };
    return {
        provider: pick('provider'),
        accession: pick('accession'),
        run: pick('request_id', 'run_id', 'job_id'),
        model: pick('model_id', 'model_ids'),
        sample: pick('sample_id', 'sample_ids'),
        chains: pick('chain_ids', 'chain_id'),
        entities: pick('entity_ids', 'entity_id'),
        coordinate: pick('backend_coordinates'),
    };
};

export const sourceCardAuthority = (source: CmSource): string => {
    const identity = sourceIdentityContext(source);
    const receipt = source.authority_receipt;
    if (source.summary) return `${sourceLabel(source)} · select to read exact authority`;
    if (!identity || !receipt) return 'Authority unavailable';
    const receiptParts = [
        identity.provider && `provider ${metadataText(identity.provider)}`,
        identity.accession && `accession ${metadataText(identity.accession)}`,
        identity.run && `run ${metadataText(identity.run)}`,
    ].filter(Boolean);
    return [
        ...receiptParts,
        `receipt ${receipt.receipt_sha256.slice(0, 12)}`,
        `registered ${source.created_at || 'time unavailable'}`,
        'available',
    ].filter(Boolean).join(' · ');
};

export const identityStringArray = (value: unknown): string[] => {
    if (typeof value === 'string' && value.length > 0) return [value];
    return asStringArray(value).filter((item) => item.length > 0);
};

export const integerList = (value: string): number[] | null => {
    const parts = value.split(',').map((item) => item.trim());
    if (!parts.length || parts.some((item) => !/^-?\d+$/.test(item))) return null;
    return parts.map(Number);
};

export const cmCoordinateCardinality = (input: {
    backend: CmBackend;
    task: CmTask;
    targetCount: number;
    seedCount: number;
    samples: number;
    referenceCount: number;
    runs: number;
    savedStepCount: number;
    networkCount: number;
    importCount: number;
    bioemu2SamplingKind?: CmBioEmu2SamplingKind;
    bioemu2PropagationMode?: CmBioEmu2PropagationMode;
    bioemu2X0Count?: number;
    bioemu2RolloutSteps?: number;
}): number => {
    if (input.backend === 'bioemu2_ensemble' && input.bioemu2SamplingKind === 'propagation') {
        const x0Count = input.bioemu2X0Count ?? 0;
        if (input.targetCount < 1 || x0Count < 1) return 0;
        const stepsMultiplier = input.bioemu2PropagationMode === 'rollout'
            ? Math.max(0, (input.bioemu2RolloutSteps ?? 0) + 1)
            : 1;
        return x0Count * input.seedCount * input.samples * stepsMultiplier;
    }
    if (input.backend === 'protenix_v2_ensemble' || input.backend === 'opendde_v2_ensemble' || input.backend === 'bioemu2_ensemble') {
        return input.targetCount * input.seedCount * input.samples;
    }
    if (input.backend === 'external_import') {
        return input.importCount;
    }
    const references = input.task === 'mse' ? Math.max(input.referenceCount, 0) : 1;
    const runs = input.task === 'transfer' ? 1 : input.runs;
    const savedSteps = input.task === 'diversity' ? input.savedStepCount : 1;
    const networks = input.task === 'diversity' ? input.networkCount : 1;
    return references * runs * savedSteps * networks * input.samples;
};

export const runIdentity = (run: CmReusableRun): string => run.request_id || run.run_id || run.job_id;
export const runLabel = (run: CmReusableRun): string => run.name || run.run_name || runIdentity(run);
export const artifactLabel = (artifact: CmReusableRun['artifacts'][number]): string =>
    artifact.name || artifact.candidate_id || artifact.artifact_id;

export const backendDisplayLabel = (backend: CmBackend): string =>
    backend === 'protenix_v2_ensemble'
        ? 'Protenix v2 ensemble'
        : backend === 'opendde_v2_ensemble'
            ? 'OpenDDE v2 ensemble'
            : backend === 'bioemu2_ensemble'
            ? 'BioEmu2 (All-Atom Ensemble)'
            : backend === 'confornets'
                ? 'ConforNets'
                : 'Immutable structure import';

export const formatSelectedInputContext = (selectedInputIdentity: CmSourceIdentityContext | null): string => (
    selectedInputIdentity ? [
        `provider ${metadataText(selectedInputIdentity.provider)}`,
        `accession ${metadataText(selectedInputIdentity.accession)}`,
        `run ${metadataText(selectedInputIdentity.run)}`,
        `model ${metadataText(selectedInputIdentity.model)}`,
        `sample ${metadataText(selectedInputIdentity.sample)}`,
        `chains ${metadataText(selectedInputIdentity.chains)}`,
        `entities ${metadataText(selectedInputIdentity.entities)}`,
        `coordinate ${metadataText(selectedInputIdentity.coordinate)}`,
    ].filter((item) => !item.endsWith('—')).join(' · ') : 'Server-owned source identity unavailable.'
);

export const hasSelectedInputContextValue = (selectedInputIdentity: CmSourceIdentityContext | null): boolean => Boolean(
    selectedInputIdentity && [
        selectedInputIdentity.provider,
        selectedInputIdentity.accession,
        selectedInputIdentity.run,
        selectedInputIdentity.model,
        selectedInputIdentity.sample,
        selectedInputIdentity.chains,
        selectedInputIdentity.entities,
    ].some((value) => value != null && value !== '' && (!Array.isArray(value) || value.length > 0)),
);
