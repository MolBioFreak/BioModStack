import { useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import {
    commitMolBioSequenceImport,
    createNucleotideSequence,
    type MolBioSequenceImportCommitResponse,
} from '../../../lib/api';
import { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { extractApiErrorMessage, newIdempotencyKey, readLegacyReferenceImportHints } from './helpers';
import { type ReferenceTab, type SavedReferenceEntry } from './types';

function ImportedMolBioRecords({ records }: { records: MolBioSequenceImportCommitResponse['records'] }) {
    const { contextHref } = useGlobalExperimentContext();
    if (!records.length) return null;
    return (
        <div data-testid="molbio-import-committed-records" className="mt-3 space-y-2 text-xs">
            <p>All imported records are saved in the shared Molecular Tools library. Open each desired revision in Molecular Tools and explicitly attach it to the Experiment. No record was automatically attached or selected for launch.</p>
            <ul>
                {records.map((record, index) => (
                    <li key={`${record.sequence_id}:${record.revision_id}:${index}`}>
                        {record.name} · {record.sequence_id} · {record.revision_id || 'revision ID not returned'} · {' '}
                        <Link to={contextHref('/designer', { molbio_sequence_id: record.sequence_id, molbio_revision_id: record.revision_id ?? null })} className="underline">
                            {record.revision_id ? 'Open exact revision in Molecular Tools' : 'Open Molecular Tools library'}
                        </Link>
                    </li>
                ))}
            </ul>
        </div>
    );
}

export interface ManagedReferenceOption {
    resource: { id: string; name: string };
    revision: {
        id: string;
        revision_number?: number | null;
        canonical_fasta_sha256?: string | null;
    };
}

interface HistoricalReferencePanelProps {
    workspaceId: string | null;
    globalExperimentId: string | null;
    exactDomainExperimentId: string | null;
    exactStateRevisionId: string | null;
    canMutateDomain: boolean;
    availabilityReason: string;
    usesMolBioReceiptLane: boolean;
    selectedMolbioSequenceId: string;
    managedReferenceBlocker: string | null;
    selectedManagedReferenceRevisionId: string;
    onSelectManagedReferenceRevisionId: (revisionId: string) => void;
    selectedManagedReference: ManagedReferenceOption | null;
    managedReferenceOptions: ManagedReferenceOption[];
    exactStateReferenceRevisionIds: Set<string>;
    pagedReferenceCount: number;
    totalManagedReferences: number | null;
    hasNextPage: boolean;
    isFetchingNextPage: boolean;
    isError: boolean;
    onFetchNextPage: () => void;
    onRetry: () => void;
}

export function HistoricalReferencePanel({
    workspaceId,
    globalExperimentId,
    exactDomainExperimentId,
    exactStateRevisionId,
    canMutateDomain,
    availabilityReason,
    usesMolBioReceiptLane,
    selectedMolbioSequenceId,
    managedReferenceBlocker,
    selectedManagedReferenceRevisionId,
    onSelectManagedReferenceRevisionId,
    selectedManagedReference,
    managedReferenceOptions,
    exactStateReferenceRevisionIds,
    pagedReferenceCount,
    totalManagedReferences,
    hasNextPage,
    isFetchingNextPage,
    isError,
    onFetchNextPage,
    onRetry,
}: HistoricalReferencePanelProps) {
    const queryClient = useQueryClient();
    const [referenceTab, setReferenceTab] = useState<ReferenceTab>('managed');
    const [pastedFasta, setPastedFasta] = useState('');
    const [newFastaName, setNewFastaName] = useState('');
    const [newFastaSeq, setNewFastaSeq] = useState('');
    const [referenceMoleculeType, setReferenceMoleculeType] = useState<'dna' | 'rna'>('dna');
    const [referenceTopology, setReferenceTopology] = useState<'linear' | 'circular'>('circular');
    const [legacyReferenceHints, setLegacyReferenceHints] = useState<SavedReferenceEntry[]>([]);
    const [legacyHintsLoaded, setLegacyHintsLoaded] = useState(false);
    const [selectedLegacyReferenceId, setSelectedLegacyReferenceId] = useState('');
    const [referenceLibraryNotice, setReferenceLibraryNotice] = useState<string | null>(null);
    const [referenceImportContext, setReferenceImportContext] = useState('');
    const [importedReferenceRecords, setImportedReferenceRecords] = useState<MolBioSequenceImportCommitResponse['records']>([]);

    const selectedLegacyReference = useMemo(
        () => legacyReferenceHints.find((entry) => entry.id === selectedLegacyReferenceId) ?? null,
        [legacyReferenceHints, selectedLegacyReferenceId],
    );

    const importReferenceToMolBio = async (fasta: string) => {
        setReferenceImportContext(`${exactDomainExperimentId}:${exactStateRevisionId}`);
        if (referenceMoleculeType === 'rna') {
            // The shared batch importer is DNA-only. Use the existing typed RNA
            // writer per independent FASTA record, retaining any partial success.
            if (!fasta.trimStart().startsWith('>')) throw new Error('RNA import requires FASTA headers.');
            const records = fasta.trim().slice(1).split(/^>/m).map((record) => {
                const newline = record.indexOf('\n');
                const name = (newline < 0 ? record : record.slice(0, newline)).trim();
                const sequence = newline < 0 ? '' : record.slice(newline + 1);
                if (!name || !sequence.trim()) throw new Error('Every RNA FASTA record requires a name and sequence.');
                return { name, sequence };
            });
            const saved: MolBioSequenceImportCommitResponse['records'] = [];
            for (const record of records) {
                try {
                    const response = await createNucleotideSequence({ ...record, sequence_type: 'rna', is_circular: referenceTopology === 'circular' });
                    saved.push({ sequence_id: response.data.id, name: response.data.name });
                    setImportedReferenceRecords([...saved]);
                } catch (error) {
                    throw new Error(`RNA import stopped at ${record.name}: ${extractApiErrorMessage(error)}. ${saved.length} earlier record(s) remain saved and listed; import only the remaining records to avoid duplicates.`);
                }
            }
            return { data: { records: saved } };
        }
        return commitMolBioSequenceImport({
            origin_surface: 'ngs',
            source_format: 'fasta',
            source_text: fasta,
            topology_default: referenceTopology,
            idempotency_key: newIdempotencyKey('ngs-reference-import'),
        });
    };

    const referenceImportSucceeded = (response: { data: MolBioSequenceImportCommitResponse }) => {
        setImportedReferenceRecords(response.data.records);
        setReferenceLibraryNotice(`Saved all ${response.data.records.length} record(s) in shared MolBio. Open the desired records below for explicit Experiment attachment; the historical launch selection is unchanged.`);
        void queryClient.invalidateQueries({ queryKey: ['molbio-ngs-sequences'] });
        void queryClient.invalidateQueries({ queryKey: ['molbio-ngs-revisions'] });
    };

    const createManagedReferenceMutation = useMutation({
        mutationFn: (fasta: string) => importReferenceToMolBio(fasta),
        onSuccess: referenceImportSucceeded,
        onError: (err: unknown) => setReferenceLibraryNotice(extractApiErrorMessage(err)),
    });

    const importLegacyReferenceMutation = useMutation({
        mutationFn: (entry: SavedReferenceEntry) => {
            if (entry.source !== 'fasta' || !entry.fasta) throw new Error('Path-only browser hints cannot be imported as sequence content. Paste the original FASTA into shared MolBio import.');
            return importReferenceToMolBio(entry.fasta);
        },
        onSuccess: referenceImportSucceeded,
        onError: (err: unknown) => setReferenceLibraryNotice(extractApiErrorMessage(err)),
    });

    return (
        <div className="bg-[var(--bg-secondary)] rounded-lg p-4 xl:col-span-1 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                    <label className="block text-sm font-medium text-[var(--text-secondary)]">Historical Domain-managed reference</label>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">Read-only compatibility for a job created before the shared MolBio and NGS reference library.</p>
                </div>
                <span className="rounded border border-border-primary px-2 py-1 text-xs text-[var(--text-secondary)]">Historical compatibility</span>
                <div className="flex flex-wrap gap-2 text-xs">
                    <button type="button" onClick={() => setReferenceTab('managed')}>Historical selection</button>
                    <button type="button" onClick={() => setReferenceTab('paste')}>Import FASTA into shared MolBio</button>
                    <button type="button" onClick={() => setReferenceTab('create')}>Create shared MolBio sequence</button>
                    <button type="button" onClick={() => setReferenceTab('legacy')}>Import browser hint into shared MolBio</button>
                </div>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/40 p-3 text-xs">
                <div>Project ID: <span className="font-mono break-all">{workspaceId || 'not selected'}</span></div><div>Global Experiment ID: <span className="font-mono break-all">{globalExperimentId || 'not selected'}</span></div>
                <div>Domain Experiment ID: <span className="font-mono break-all">{exactDomainExperimentId || 'not selected'}</span></div><div>Selected state revision ID: <span className="font-mono break-all">{exactStateRevisionId || 'not selected'}</span></div>
                <div>Reference resource ID: <span className="font-mono break-all">{selectedManagedReference?.resource.id || 'not selected'}</span></div><div>Reference revision ID: <span className="font-mono break-all">{selectedManagedReference?.revision.id || 'not selected'}</span></div>
                <div className="md:col-span-2">Canonical FASTA SHA-256: <span className="font-mono break-all">{selectedManagedReference?.revision.canonical_fasta_sha256 || 'not selected'}</span></div>
            </div>
            {usesMolBioReceiptLane ? <p className="rounded border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] p-3 text-xs text-[var(--accent-primary)]">MolBio one-time receipt handoff is active for {selectedMolbioSequenceId}. Managed-reference authority cannot be mixed with this receipt/comparison-panel lane.</p> : managedReferenceBlocker ? <p role="alert" className="rounded border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-xs text-[var(--warning)]">Managed launch disabled: {managedReferenceBlocker}</p> : null}
            {referenceTab === 'managed' && <div className="space-y-2">
                <select value={selectedManagedReferenceRevisionId} onChange={(event) => onSelectManagedReferenceRevisionId(event.target.value)} disabled={usesMolBioReceiptLane} className="w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 text-sm disabled:opacity-50">
                    <option value="">Select immutable managed revision…</option>{selectedManagedReferenceRevisionId && !selectedManagedReference && <option value={selectedManagedReferenceRevisionId}>{selectedManagedReferenceRevisionId} · selected revision not loaded</option>}{managedReferenceOptions.map(({ resource, revision }) => <option key={revision.id} value={revision.id}>{resource.name} · rev {revision.revision_number} · {revision.id}{exactStateReferenceRevisionIds.has(revision.id) ? ' · selected-state member' : ' · not in selected state'}</option>)}
                </select>
                {!usesMolBioReceiptLane && totalManagedReferences !== null && <p className="text-xs">Loaded {pagedReferenceCount} of {totalManagedReferences} reference revisions. Summaries are navigation metadata, not verified native artifacts.</p>}
                {!usesMolBioReceiptLane && hasNextPage && <button type="button" disabled={isFetchingNextPage} onClick={onFetchNextPage}>Load more reference revisions</button>}
                {!usesMolBioReceiptLane && isError && <p role="alert" className="text-xs">Reference summary page could not be loaded. Existing exact selection is retained. <button type="button" onClick={onRetry}>Retry reference summaries</button></p>}
                {!usesMolBioReceiptLane && totalManagedReferences === 0 && <p className="text-xs text-[var(--text-secondary)]">No managed references belong to this exact Domain Experiment.</p>}
            </div>}
            {(referenceTab === 'paste' || referenceTab === 'create' || referenceTab === 'legacy') && <div className="grid grid-cols-2 gap-2">
                <label className="text-xs">Molecule type<select aria-label="Shared reference molecule type" value={referenceMoleculeType} onChange={(event) => setReferenceMoleculeType(event.target.value as 'dna' | 'rna')} className="mt-1 w-full bg-[var(--bg-tertiary)] rounded p-2"><option value="dna">DNA</option><option value="rna">RNA</option></select></label>
                <label className="text-xs">Topology<select aria-label="Shared reference topology" value={referenceTopology} onChange={(event) => setReferenceTopology(event.target.value as 'linear' | 'circular')} className="mt-1 w-full bg-[var(--bg-tertiary)] rounded p-2"><option value="circular">Circular</option><option value="linear">Linear</option></select></label>
            </div>}
            {referenceTab === 'paste' && <div className="space-y-2">
                <textarea value={pastedFasta} onChange={(event) => setPastedFasta(event.target.value)} placeholder={'>my_reference\nATCGATCG…'} rows={6} className="w-full bg-[var(--bg-tertiary)] border rounded px-3 py-2 text-sm font-mono" />
                <button type="button" onClick={() => createManagedReferenceMutation.mutate(pastedFasta)} disabled={!canMutateDomain || usesMolBioReceiptLane || createManagedReferenceMutation.isPending || !pastedFasta.trim()} title={!canMutateDomain ? availabilityReason : undefined} className="px-3 py-2 rounded border disabled:opacity-40">{createManagedReferenceMutation.isPending ? 'Saving shared MolBio records…' : 'Save to shared MolBio'}</button>
            </div>}
            {referenceTab === 'create' && <div className="space-y-2">
                <input value={newFastaName} onChange={(event) => setNewFastaName(event.target.value)} placeholder="Managed reference and sequence name" className="w-full bg-[var(--bg-tertiary)] border rounded px-3 py-2 text-sm" /><textarea value={newFastaSeq} onChange={(event) => setNewFastaSeq(event.target.value)} placeholder="Raw nucleotide sequence (declared DNA or RNA; server validated)" rows={4} className="w-full bg-[var(--bg-tertiary)] border rounded px-3 py-2 text-sm font-mono" />
                <button type="button" onClick={() => createManagedReferenceMutation.mutate(`>${newFastaName.trim()}\n${newFastaSeq}`)} disabled={!canMutateDomain || usesMolBioReceiptLane || createManagedReferenceMutation.isPending || !newFastaName.trim() || !newFastaSeq.trim()} title={!canMutateDomain ? availabilityReason : undefined} className="px-3 py-2 rounded border disabled:opacity-40">{createManagedReferenceMutation.isPending ? 'Saving shared MolBio records…' : 'Save to shared MolBio'}</button>
            </div>}
            {referenceTab === 'legacy' && <div className="space-y-2 rounded border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] p-3">
                <p className="text-xs text-[var(--warning)]">Import an older browser-saved reference into MolBio before using it.</p><button type="button" onClick={() => { const hints = readLegacyReferenceImportHints(); setLegacyReferenceHints(hints); setLegacyHintsLoaded(true); setSelectedLegacyReferenceId(hints[0]?.id ?? ''); setReferenceLibraryNotice(hints.length ? `Loaded ${hints.length} untrusted browser hint(s).` : 'No legacy browser reference hints were found.'); }} className="px-3 py-2 rounded border text-sm">Read legacy browser hints</button>
                {legacyHintsLoaded && legacyReferenceHints.length > 0 && <><select value={selectedLegacyReferenceId} onChange={(event) => setSelectedLegacyReferenceId(event.target.value)} className="w-full bg-[var(--bg-tertiary)] border rounded px-3 py-2 text-sm">{legacyReferenceHints.map((entry) => <option key={entry.id} value={entry.id}>{entry.name} · untrusted {entry.source} hint</option>)}</select>{selectedLegacyReference && <div className="text-xs"><div>Hint ID: <span className="font-mono">{selectedLegacyReference.id}</span></div>{selectedLegacyReference.source === 'path' && <div className="text-[var(--warning)]">Path-only hint: paste the original FASTA; a path is not sequence content.</div>}</div>}<button type="button" onClick={() => selectedLegacyReference && importLegacyReferenceMutation.mutate(selectedLegacyReference)} disabled={!selectedLegacyReference || !canMutateDomain || usesMolBioReceiptLane || importLegacyReferenceMutation.isPending} title={!canMutateDomain ? availabilityReason : undefined} className="px-3 py-2 rounded border disabled:opacity-40">{importLegacyReferenceMutation.isPending ? 'Importing…' : 'Save browser hint to shared MolBio'}</button></>}
            </div>}
            <ImportedMolBioRecords records={referenceImportContext === `${exactDomainExperimentId}:${exactStateRevisionId}` ? importedReferenceRecords : []} />
            {referenceMoleculeType === 'rna' && referenceTab !== 'managed' && <p className="text-xs">RNA records use the shared RNA writer and preserve topology. The declared RNA alphabet canonicalizes T to U. Records are saved independently; any partial completion is listed. Open Molecular Tools to choose and attach the saved revision explicitly.</p>}
            {referenceLibraryNotice && <p role="status" className="text-xs text-[var(--text-secondary)]">{referenceLibraryNotice}</p>}
        </div>
    );
}
