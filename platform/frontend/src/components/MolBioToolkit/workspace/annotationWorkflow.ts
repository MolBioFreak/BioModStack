import type { AutoAnnotateSettings } from '../AutoAnnotatePanel';
import type { SelectionFeatureInput } from '../SelectionActionDialog';
import { getFeatureColor } from '../featureCatalog';
import type { Feature, SequenceData } from '../types';
import {
    assertAnnotationTopology,
    resolveAnnotationAlignmentPolicy,
    resolveAnnotationSequenceAlignment,
    transformFeatureForAlignment,
} from '../utils/annotationTransfer';
import {
    assertAnnotationArtifactChecksum,
    type AnnotationSourceProvenance,
} from '../utils/annotationSources';
import { featureLength, featureOverlapLength } from '../utils/features';
import {
    hasExplicitNucleotideStrandednessMetadata,
    inferNucleotideMoleculeMetadataFromParsedRecord,
} from '../utils/nucleotides';
import type { SelectionSnapshot } from '../utils/selectionActions';
import { normalizeFeatureList, normalizeFeatureRecord } from '../utils/sequenceRecord';

const AUTO_ANNOTATE_TYPE_COLORS: Record<string, string> = {
    CDS: '#22c55e',
    gene: '#16a34a',
    promoter: '#8b5cf6',
    terminator: '#ef4444',
    rep_origin: '#ec4899',
    misc_feature: '#3b82f6',
    primer_bind: '#f59e0b',
};

async function sha256Hex(content: BufferSource): Promise<string> {
    const digest = await crypto.subtle.digest('SHA-256', content);
    return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

export async function prepareImportedAnnotations(
    file: File,
    sequenceData: SequenceData,
    publishedSource?: AnnotationSourceProvenance,
): Promise<{ features: Feature[]; summary: string }> {
    const fileBytes = await file.arrayBuffer();
    const sourceFileSha256 = await sha256Hex(fileBytes);
    if (publishedSource) {
        assertAnnotationArtifactChecksum(publishedSource, sourceFileSha256);
    }

    const { anyToJson } = await import('@teselagen/bio-parsers');
    const result = await anyToJson(file, {
        fileName: file.name,
        inclusive1BasedStart: false,
        inclusive1BasedEnd: true,
        jsonType: 'json',
    });
    const results = Array.isArray(result) ? result : [result];
    const parserMessages = results.flatMap((entry) => Array.isArray(entry?.messages)
        ? entry.messages.map((message: unknown) => String(message))
        : []);
    if (results.some((entry) => entry?.success === false)) {
        const detail = parserMessages.length > 0 ? `: ${parserMessages.join('; ')}` : '';
        throw new Error(`The annotated file parser reported a failure${detail}`);
    }
    const parsedRecords = results
        .map((entry) => entry?.parsedSequence)
        .filter((entry): entry is NonNullable<typeof entry> => Boolean(entry));
    if (parsedRecords.length === 0) throw new Error('The annotated file could not be parsed.');
    if (parsedRecords.length !== 1) throw new Error('Annotation transfer requires exactly one sequence record per file.');
    const parsed = parsedRecords[0];

    const moleculeMetadata = inferNucleotideMoleculeMetadataFromParsedRecord(parsed);
    const importedType = parsed.isProtein ? 'protein' : moleculeMetadata.sequenceType;
    if (importedType === 'protein' || importedType !== sequenceData.sequenceType) {
        throw new Error(`Annotated-file molecule type (${importedType}) does not match the open ${sequenceData.sequenceType.toUpperCase()} construct.`);
    }

    const sourceStrandednessExplicit = hasExplicitNucleotideStrandednessMetadata(parsed);
    const alignmentPolicy = resolveAnnotationAlignmentPolicy(
        {
            sequenceType: moleculeMetadata.sequenceType,
            moleculeStrandedness: moleculeMetadata.moleculeStrandedness ?? 'unknown',
            strandednessExplicit: sourceStrandednessExplicit,
        },
        {
            sequenceType: sequenceData.sequenceType,
            moleculeStrandedness: sequenceData.moleculeStrandedness ?? 'unknown',
            strandednessExplicit: sequenceData.moleculeStrandedness !== undefined,
        },
    );
    assertAnnotationTopology(Boolean(parsed.circular), sequenceData.circular);
    const importedSequence = String(parsed.sequence || '');
    const alignment = resolveAnnotationSequenceAlignment(
        importedSequence,
        sequenceData.sequence,
        sequenceData.circular,
        alignmentPolicy,
    );
    const parsedFeatures = parsed.features || [];
    if (parsedFeatures.length === 0) {
        throw new Error('The annotated file contains no feature annotations to transfer.');
    }

    const importedAt = new Date().toISOString();
    const sourceSequenceSha256 = await sha256Hex(new TextEncoder().encode(importedSequence));
    const targetSequenceSha256 = await sha256Hex(new TextEncoder().encode(sequenceData.sequence));
    const importedFeatures = parsedFeatures.map((rawFeature: UntypedApiValue, index: number) => {
        const fallbackId = `annotation_import_${Date.now()}_${index}`;
        const normalized = normalizeFeatureRecord(rawFeature, fallbackId);
        const transformed = transformFeatureForAlignment(normalized, alignment);
        return {
            ...transformed,
            id: fallbackId,
            provenance: {
                ...(transformed.provenance || {}),
                annotation_import: {
                    provider: publishedSource?.provider ?? 'user_file',
                    source_origin: publishedSource?.source_url ?? 'user_provided_origin_unknown',
                    source_id: publishedSource?.source_id,
                    published_source: publishedSource,
                    source_file: file.name,
                    source_media_type: file.type || 'application/octet-stream',
                    source_byte_count: file.size,
                    source_file_sha256: sourceFileSha256,
                    source_sequence_sha256: sourceSequenceSha256,
                    target_sequence_sha256: targetSequenceSha256,
                    source_topology: parsed.circular ? 'circular' : 'linear',
                    source_sequence_type: moleculeMetadata.sequenceType,
                    source_strandedness: moleculeMetadata.moleculeStrandedness,
                    source_strandedness_explicit: sourceStrandednessExplicit,
                    parser: '@teselagen/bio-parsers:anyToJson',
                    parser_version: '0.4.32',
                    parser_messages: parserMessages,
                    match_mode: alignment.mode,
                    rotation_offset: alignment.rotation,
                    reverse_complement: alignment.reverseComplement,
                    imported_at: importedAt,
                    source_feature_record: rawFeature,
                },
            },
        };
    });

    const transferredFeatures = normalizeFeatureList(importedFeatures)
        .sort((left, right) => left.start - right.start || left.end - right.end || left.name.localeCompare(right.name));
    const parserMessage = parserMessages.length > 0 ? ` Parser messages retained: ${parserMessages.length}.` : '';
    return {
        features: transferredFeatures,
        summary: `Imported ${transferredFeatures.length} feature annotations from ${file.name} using ${alignment.mode.replaceAll('_', ' ')} sequence alignment.${parserMessage}`,
    };
}

export async function fetchAutoAnnotatedFeatures(
    sequenceData: SequenceData,
    settings: AutoAnnotateSettings,
): Promise<{ mergedFeatures: Feature[]; addedCount: number; skippedCount: number; message: string } | null> {
    const response = await fetch('/api/molbio/auto-annotate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            sequence: sequenceData.sequence,
            is_linear: !sequenceData.circular,
            detailed: settings.detailed,
            min_identity: settings.minIdentity,
        }),
    });
    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const { features: detectedFeatures, message } = await response.json();
    const filteredFeatures = settings.filterFragments
        ? detectedFeatures.filter((f: UntypedApiValue) => !f.is_fragment)
        : detectedFeatures;
    if (filteredFeatures.length === 0) return null;

    const newFeatures: Feature[] = filteredFeatures.map((f: UntypedApiValue, i: number) => ({
        id: `auto_${Date.now()}_${i}`,
        name: f.name,
        type: f.type,
        start: f.start,
        end: f.end,
        strand: f.strand,
        color: AUTO_ANNOTATE_TYPE_COLORS[f.type] || '#6b7280',
        description: f.description || undefined,
        notes: {
            source: 'pLannotate',
            identity_pct: Number(f.identity_pct.toFixed(1)),
            match_length_pct: Number(f.match_length_pct.toFixed(1)),
            database: f.database,
            is_fragment: Boolean(f.is_fragment),
        },
        qualifiers: {
            source: 'pLannotate',
            identity_pct: Number(f.identity_pct.toFixed(1)),
            match_length_pct: Number(f.match_length_pct.toFixed(1)),
            database: f.database,
            is_fragment: Boolean(f.is_fragment),
        },
        provenance: {
            workflow: 'auto_annotate',
            engine: 'pLannotate',
            detailed: settings.detailed,
            min_identity: settings.minIdentity,
        },
    }));

    const existingFeatures = sequenceData.features;
    const uniqueNewFeatures = newFeatures.filter(newF => !existingFeatures.some(existingF => {
        const sameName = existingF.name.toLowerCase() === newF.name.toLowerCase();
        const sameType = existingF.type === newF.type;
        if (!sameName || !sameType) return false;
        const overlapLength = featureOverlapLength(existingF, newF);
        const minLength = Math.min(featureLength(newF), featureLength(existingF));
        return minLength > 0 && (overlapLength / minLength) > 0.8;
    }));

    const mergedFeatures = normalizeFeatureList([...sequenceData.features, ...uniqueNewFeatures]).sort((a, b) =>
        a.start - b.start || a.end - b.end || a.name.localeCompare(b.name),
    );
    return {
        mergedFeatures,
        addedCount: uniqueNewFeatures.length,
        skippedCount: newFeatures.length - uniqueNewFeatures.length,
        message,
    };
}

export function buildQuickAddFeature(snapshot: SelectionSnapshot, input: SelectionFeatureInput): Feature {
    const segments = snapshot.ranges.map((range) => ({ start: range.start, end: range.end }));
    return {
        id: `feature_${Date.now().toString(36)}`,
        name: input.name,
        type: input.type,
        start: snapshot.placement.start,
        end: snapshot.placement.end,
        strand: input.strand,
        color: input.color || getFeatureColor(input.type),
        description: input.description || undefined,
        notes: {
            source: 'selection_dialog',
            ...(input.description ? { note: input.description } : {}),
        },
        qualifiers: { source: 'selection_dialog' },
        provenance: {
            workflow: 'selection_dialog',
            wraps_origin: snapshot.placement.wrapsOrigin,
            selected_ranges: snapshot.ranges,
        },
        segments: segments.length > 1 ? segments : undefined,
    };
}
