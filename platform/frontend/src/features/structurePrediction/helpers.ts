import { isGenericChainPlaceholder, MAX_CHAIN_LABEL_LENGTH } from '../../lib/api/proteinChainLabels';
import { stripBlobRefsForResubmission } from '../../lib/blobRefs';
import type { ModelDocumentationTopic } from '../../components/ModelDocumentationLinks';
import type { ChainDisplayNameItem } from './types';
import { hydrateEsmfold2Document, withoutEsmfold2Annotations } from '../../components/Esmfold2ChemistryControls';
import type { ProtenixComponent } from '../../components/protenixChemistry';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import { detectStructureFormat } from '../../utils/pdbUtils';
import type { VariantSequence } from '../../utils/mutationUtils';

export const parseChainIdList = (value: unknown): string[] => {
    if (typeof value !== 'string') return [];
    return value
        .split(/[|,]/)
        .map((token) => token.trim())
        .filter(Boolean);
};

export const normalizeProteinSequence = (value: unknown): string => (
    typeof value === 'string'
        ? value.toUpperCase().replace(/[^A-Z]/g, '')
        : ''
);

export const isProteinComponent = (component: UntypedApiValue): boolean => {
    const type = String(component?.type || '').trim().toLowerCase();
    return type === 'protein' || type === 'peptide';
};

export const looksLikeAntibodyVariableDomain = (sequence: string): boolean => {
    const normalized = normalizeProteinSequence(sequence);
    if (normalized.length < 90 || normalized.length > 180) return false;
    return ['QVQL', 'EVQL', 'QLQL', 'QVQ', 'EVQ', 'VQLA', 'DIQM', 'EIVL'].some((prefix) => normalized.startsWith(prefix));
};

export const resolveInitialPrimaryProteinComponent = (initialValues?: Record<string, UntypedApiValue>) => {
    const components = Array.isArray(initialValues?.complex_components) ? initialValues.complex_components : [];
    const proteinComponents = components.filter(isProteinComponent);
    if (proteinComponents.length === 0) return null;

    const preferredIds = [
        ...parseChainIdList(initialValues?.primary_chain_id),
        ...parseChainIdList(initialValues?.target_chains),
        ...parseChainIdList(initialValues?.sequence_batch_component_id),
        ...parseChainIdList(initialValues?.binder_chains),
        ...parseChainIdList(initialValues?.antibody_chains),
    ];
    for (const chainId of preferredIds) {
        const matched = proteinComponents.find((component: UntypedApiValue) => String(component?.id || '').trim() === chainId);
        if (matched) return matched;
    }

    const preferredSequence = normalizeProteinSequence(initialValues?.sequence || initialValues?.sequence_input);
    if (preferredSequence) {
        const matched = proteinComponents.find((component: UntypedApiValue) => normalizeProteinSequence(component?.sequence) === preferredSequence);
        if (matched) return matched;
    }

    const antibodyLike = proteinComponents.find((component: UntypedApiValue) => looksLikeAntibodyVariableDomain(String(component?.sequence || '')));
    if (antibodyLike) return antibodyLike;

    return proteinComponents[0];
};

export const hydrateMdPredictionComposition = (saved?: Record<string, UntypedApiValue>) => {
    const hydrated = hydrateEsmfold2Document(stripBlobRefsForResubmission(structuredClone(saved)));
    if (typeof saved?.md_exact_sequence === 'string') {
        // Use the existing composition owner's selected primary component, not
        // a backbone or a fabricated binder target. Preserve all other members.
        const primary = resolveInitialPrimaryProteinComponent(hydrated);
        if (primary) primary.sequence = saved.md_exact_sequence;
    }
    return hydrated;
};

export const clampRecyclingSteps = (value: unknown, maxSteps: number): number => {
    const parsed = Number.parseInt(String(value), 10);
    if (!Number.isFinite(parsed)) return 3;
    return Math.max(1, Math.min(maxSteps, parsed));
};

export const clampSamplingSteps = (value: unknown, maxSteps: number): number => {
    const parsed = Number.parseInt(String(value), 10);
    if (!Number.isFinite(parsed)) return 200;
    return Math.max(1, Math.min(maxSteps, parsed));
};

export const parseContentDispositionFilename = (header: string | null): string | null => {
    if (!header) return null;
    const utf8Match = /filename[*]=UTF-8''([^;\r\n]+)/i.exec(header);
    if (utf8Match?.[1]) {
        try { return decodeURIComponent(utf8Match[1].trim()); } catch { return utf8Match[1].trim(); }
    }
    const quotedMatch = /filename="([^"]+)"/i.exec(header);
    if (quotedMatch?.[1]) return quotedMatch[1].trim();
    const plainMatch = /filename=([^;\r\n]+)/i.exec(header);
    return plainMatch?.[1]?.trim() || null;
};

export const variantsToFastaText = (variants: Array<{ name: string; sequence: string }>): string => (
    variants
        .filter((v) => v && typeof v.sequence === 'string' && v.sequence.trim())
        .map((v, idx) => `>${(v.name || `variant_${idx + 1}`).trim()}\n${v.sequence.trim()}`)
        .join('\n')
);

export const sanitizeSequenceInput = (value: string) => value.toUpperCase().replace(/[^A-Z]/g, '');

export const canonicalTargetSourceName = (
    target: SelectedTarget | null,
    contentType?: string | null,
    preferredFilename?: string | null,
    contentHint?: string,
) => {
    const candidateName = (preferredFilename || target?.document?.logical_path?.split('/').pop() || target?.name || 'target').trim();
    const raw = (candidateName || 'target').replace(/[^A-Za-z0-9._-]+/g, '_');
    const lower = raw.toLowerCase();
    if (lower.endsWith('.pdb') || lower.endsWith('.cif') || lower.endsWith('.mmcif')) return raw;
    const docFormat = String(target?.document?.format || '').toLowerCase();
    const mime = String(contentType || '').toLowerCase();
    const urlHint = String(target?.url || target?.path || '').toLowerCase();
    const isCif =
        docFormat === 'cif' || docFormat === 'mmcif'
        || mime.includes('mmcif') || mime.includes('cif')
        || urlHint.includes('format=cif') || urlHint.endsWith('.cif') || urlHint.endsWith('.mmcif')
        || (contentHint ? detectStructureFormat(contentHint, raw) === 'cif' : false);
    return isCif ? `${raw}.cif` : `${raw}.pdb`;
};

export const extractInitialMutagenesisVariants = (raw: unknown): VariantSequence[] => {
    if (!Array.isArray(raw)) return [];
    return raw
        .filter((item: UntypedApiValue) => item && typeof item.sequence === 'string' && item.sequence.trim())
        .map((item: UntypedApiValue, idx: number) => ({
            name: String(item.name || `variant_${idx + 1}`),
            sequence: String(item.sequence).trim(),
            mutations: Array.isArray(item.mutations) ? item.mutations : [],
        }));
};

export const toInitialRosterComponent = (component: ProtenixComponent, stripEsmAnnotations: boolean): ProtenixComponent => {
    const sanitized = stripBlobRefsForResubmission(component);
    // Native ordered ID lists use the existing counted-roster representation.
    const roster = Array.isArray(sanitized.id)
        ? { ...sanitized, id: sanitized.id[0], copy_ids: [...sanitized.id] }
        : sanitized;
    return stripEsmAnnotations ? withoutEsmfold2Annotations(roster) : roster;
};

export const buildChainDisplayItems = (
    primaryChainId: string,
    sequenceName: string,
    ligands: Array<{ id: string; copy_ids?: string[]; name?: string; type: string }>,
    chainLabelOverrides: Record<string, string>,
): ChainDisplayNameItem[] => {
    const items: ChainDisplayNameItem[] = [];
    const seen = new Set<string>();
    const primaryId = (primaryChainId || 'A').trim() || 'A';
    seen.add(primaryId);
    const autoPrimary = !isGenericChainPlaceholder(primaryId, sequenceName) ? sequenceName.trim() : '';
    items.push({
        chainId: primaryId,
        role: 'Primary',
        type: 'protein',
        value: chainLabelOverrides[primaryId] !== undefined ? chainLabelOverrides[primaryId] : autoPrimary,
        placeholder: autoPrimary || `Display name for chain ${primaryId}`,
    });
    for (const ligand of ligands) {
        const ids = Array.isArray(ligand.copy_ids) && ligand.copy_ids.length > 0 ? ligand.copy_ids : [ligand.id];
        const rawLigandName = (ligand.name || '').trim();
        const autoLigandName = rawLigandName
            && !isGenericChainPlaceholder(ligand.id, rawLigandName)
            && !/^Protein Chain \(\d+aa\)$/i.test(rawLigandName)
            ? rawLigandName
            : '';
        for (const rawId of ids) {
            const cid = String(rawId || '').trim();
            if (!cid || seen.has(cid)) continue;
            seen.add(cid);
            items.push({
                chainId: cid,
                role: ligand.type === 'protein' || ligand.type === 'peptide' ? 'Partner' : ligand.type.toUpperCase(),
                type: ligand.type,
                value: chainLabelOverrides[cid] !== undefined ? chainLabelOverrides[cid] : autoLigandName,
                placeholder: autoLigandName || `Display name for chain ${cid}`,
            });
        }
    }
    return items;
};

export const buildResolvedChainLabels = (chainDisplayItems: ChainDisplayNameItem[]): Record<string, string> => {
    const result: Record<string, string> = {};
    for (const item of chainDisplayItems) {
        const trimmed = item.value.trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
        if (trimmed) result[item.chainId] = trimmed;
    }
    return result;
};

export const resolveStructureDocumentationTopics = (flags: {
    isBoltzCpLaunch: boolean;
    usesBoltz: boolean;
    usesProtenix: boolean;
    usesOpendde: boolean;
    usesEsmFold2: boolean;
}): ModelDocumentationTopic[] => {
    if (flags.isBoltzCpLaunch) return ['fold_cp', 'boltz2'];
    const topics: ModelDocumentationTopic[] = [];
    if (flags.usesBoltz) topics.push('boltz2');
    if (flags.usesProtenix) topics.push('protenix');
    if (flags.usesOpendde) topics.push('opendde');
    if (flags.usesEsmFold2) topics.push('esmfold2');
    return topics.length > 0 ? topics : ['boltz2'];
};
