import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AxiosError, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMocks = vi.hoisted(() => ({
    fetchNucleotideSequences: vi.fn(),
    fetchNucleotideSequence: vi.fn(),
    createNucleotideSequence: vi.fn(),
    updateNucleotideSequence: vi.fn(),
    deleteNucleotideSequence: vi.fn(),
    commitMolBioSequenceImport: vi.fn(),
    fetchMolecularRevision: vi.fn(),
    alignMolBioSequences: vi.fn(),
    saveMolBioAlignment: vi.fn(),
    fetchSavedMolBioAlignment: vi.fn(),
    fetchCompletedNgsRuns: vi.fn(),
    fetchNgsRunConsensus: vi.fn(),
}));

vi.mock('../../src/lib/api', async (original) => {
    const actual = await original<Record<string, unknown>>();
    return {
        ...actual,
        fetchNucleotideSequences: apiMocks.fetchNucleotideSequences,
        fetchNucleotideSequence: apiMocks.fetchNucleotideSequence,
        createNucleotideSequence: apiMocks.createNucleotideSequence,
        updateNucleotideSequence: apiMocks.updateNucleotideSequence,
        deleteNucleotideSequence: apiMocks.deleteNucleotideSequence,
        commitMolBioSequenceImport: apiMocks.commitMolBioSequenceImport,
        fetchMolecularRevision: apiMocks.fetchMolecularRevision,
        alignMolBioSequences: apiMocks.alignMolBioSequences,
        saveMolBioAlignment: apiMocks.saveMolBioAlignment,
        fetchSavedMolBioAlignment: apiMocks.fetchSavedMolBioAlignment,
        fetchCompletedNgsRuns: apiMocks.fetchCompletedNgsRuns,
        fetchNgsRunConsensus: apiMocks.fetchNgsRunConsensus,
    };
});

vi.mock('../../src/components/experiments/GlobalExperimentContext', () => ({
    useGlobalExperimentContext: () => ({
        workspaces: [],
        workspaceId: null,
        globalExperimentId: null,
        domainExperimentId: null,
        stateRevisionId: null,
        updateQueryParams: vi.fn(),
        contextHref: (path: string) => path,
    }),
}));

import {
    consumeMolBioAlignmentHandoff,
    peekMolBioAlignmentHandoff,
    stageMolBioAlignmentHandoff,
} from '../../src/lib/ngsResultRouting';
import { AlignmentPanel } from '../../src/components/MolBioToolkit/panels/AlignmentPanel';
import { EditPanel } from '../../src/components/MolBioToolkit/panels/EditPanel';
import { SearchPanel } from '../../src/components/MolBioToolkit/panels/SearchPanel';
import {
    createHistoryState,
    historyReducer,
    reconcileSavedHistory,
} from '../../src/components/MolBioToolkit/hooks/useSequenceHistory';
import {
    buildBasePrefixSums,
    windowGcFromPrefix,
} from '../../src/components/MolBioToolkit/utils/gcTrackPolicy';
import { calculateGcPercentPrecise } from '../../src/components/MolBioToolkit/utils/nucleotides';
import { StaleEditConflictBanner } from '../../src/components/MolBioToolkit/workspace/WorkspaceChrome';
import { useMolecularQuery } from '../../src/components/MolBioToolkit/workspace/useMolecularQuery';
import { useWorkspaceTabs } from '../../src/components/MolBioToolkit/workspace/useWorkspaceTabs';
import { useSequenceShelfAndPersistence } from '../../src/components/MolBioToolkit/workspace/useSequenceShelfAndPersistence';
import { useMolecularDeepLinksAndRestore } from '../../src/components/MolBioToolkit/workspace/useMolecularDeepLinksAndRestore';
import {
    applyDeleteEdit,
    applyReplaceEdit,
    applyTransformEdit,
} from '../../src/components/MolBioToolkit/utils/sequenceEdits';
import { genbankPrimerFeatures } from '../../src/components/MolBioToolkit/utils/exportData';
import {
    normalizeLegacyWrappedFeature,
    transformFeatureForSelection,
} from '../../src/components/MolBioToolkit/utils/features';
import { setOrigin } from '../../src/components/MolBioToolkit/utils/setOrigin';
import { buildNickingMapAnnotations } from '../../src/components/MolBioToolkit/sequenceViewer/geometry';
import type { SavedAlignmentDetail, SequenceData } from '../../src/components/MolBioToolkit/types';

function makeSequenceData(overrides: Partial<SequenceData> = {}): SequenceData {
    return {
        name: 'pTest',
        sequence: 'ATGGCCATTGTAATGGGCCGCTGAAAGGGTGCCCGATAG',
        circular: false,
        sequenceType: 'dna',
        moleculeStrandedness: 'double',
        moleculeOrientation: 'not_applicable',
        moleculeLabel: 'dsDNA',
        features: [],
        primers: [],
        translations: [],
        analysisTracks: [],
        version: 2,
        currentRevisionId: 'rev-2',
        ...overrides,
    };
}

function make409Error(detail: Record<string, unknown>): AxiosError {
    const config = { headers: {} } as InternalAxiosRequestConfig;
    return new AxiosError('Conflict', 'ERR_BAD_REQUEST', config, null, {
        status: 409,
        statusText: 'Conflict',
        headers: {},
        config,
        data: { detail },
    });
}

describe('Lane 1C: Record integrity, stale-edit CAS, NGS handoffs, Alignment save/reopen, and coordinate fixes', () => {
    let host: HTMLDivElement;
    let root: ReturnType<typeof createRoot>;
    let queryClient: QueryClient;

    beforeEach(() => {
        localStorage.clear();
        sessionStorage.clear();
        vi.clearAllMocks();
        apiMocks.fetchNucleotideSequences.mockResolvedValue({
            data: [],
            headers: { 'x-bns-sequence-scope': 'unassigned' },
        });
        host = document.createElement('div');
        document.body.appendChild(host);
        root = createRoot(host);
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    });

    afterEach(async () => {
        await act(async () => {
            root.unmount();
        });
        queryClient.clear();
        host.remove();
        vi.unstubAllGlobals();
    });

    it('preserves local draft on 409 stale_sequence_revision and supports Overwrite and Save as Copy', async () => {
        let latestTabs!: ReturnType<typeof useWorkspaceTabs>;
        let latestShelf!: ReturnType<typeof useSequenceShelfAndPersistence>;

        function Harness() {
            const query = useMolecularQuery();
            const tabs = useWorkspaceTabs({
                exactMolecularRevision: query.exactMolecularRevision,
                requestedMolecularSequenceId: query.requestedMolecularSequenceId,
                requestedMolecularRevisionId: query.requestedMolecularRevisionId,
                hasExactMolecularPair: query.hasExactMolecularPair,
                molecularOpenRequestApproved: query.molecularOpenRequestApproved,
                setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
            });
            const shelf = useSequenceShelfAndPersistence(query, tabs);
            latestTabs = tabs;
            latestShelf = shelf;
            return (
                <div>
                    {shelf.staleConflict && (
                        <StaleEditConflictBanner
                            conflict={shelf.staleConflict}
                            onSaveCopy={shelf.resolveStaleConflictSaveCopy}
                            onReloadLatest={shelf.resolveStaleConflictReloadLatest}
                            onOverwrite={shelf.resolveStaleConflictOverwrite}
                            onDismiss={shelf.dismissStaleConflict}
                        />
                    )}
                </div>
            );
        }

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/designer']}>
                        <Harness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        await act(async () => {
            latestTabs.openWorkspace(makeSequenceData({ name: 'pCas', sequence: 'ACGTACGT', version: 2, currentRevisionId: 'rev-2' }), {
                sequenceId: 'seq-1',
                dirty: false,
            });
        });

        await act(async () => {
            latestTabs.setSequenceData((cur) => ({ ...cur, sequence: 'ACGTACGTGGGG' }), 'Append GGGG');
        });
        expect(latestTabs.isDirty).toBe(true);
        expect(latestTabs.canUndo).toBe(true);

        apiMocks.updateNucleotideSequence.mockRejectedValueOnce(make409Error({
            code: 'stale_sequence_revision',
            message: 'This construct was modified elsewhere since you loaded it.',
            expected_version: 2,
            expected_revision_id: 'rev-2',
            current_version: 3,
            current_revision_id: 'rev-3',
            current_name: 'pCas_updated',
            current_updated_at: '2026-12-21T18:00:00',
        }));

        let saved = true;
        await act(async () => {
            saved = await latestShelf.saveSequence();
        });
        expect(saved).toBe(false);
        expect(latestTabs.sequenceData.sequence).toBe('ACGTACGTGGGG');
        expect(latestTabs.canUndo).toBe(true);
        expect(latestTabs.isDirty).toBe(true);
        expect(latestShelf.staleConflict).toMatchObject({
            sequenceId: 'seq-1',
            expectedVersion: 2,
            currentVersion: 3,
            currentRevisionId: 'rev-3',
        });
        expect(host.textContent).toContain('Construct updated elsewhere');

        // Resolve via Overwrite Server -> retries PUT with expected_version: 3, expected_revision_id: 'rev-3'
        apiMocks.updateNucleotideSequence.mockResolvedValueOnce({
            data: {
                id: 'seq-1',
                name: 'pCas',
                description: null,
                sequence: 'ACGTACGTGGGG',
                sequence_type: 'dna',
                molecule_strandedness: 'double',
                molecule_orientation: 'not_applicable',
                molecule_label: 'dsDNA',
                is_circular: false,
                length: 12,
                features: [],
                primers: [],
                organism: null,
                accession: null,
                source_file: null,
                gc_content: 66.7,
                parent_id: null,
                operation: null,
                operation_params: null,
                version: 4,
                current_revision_id: 'rev-4',
                created_at: '2026-12-21T18:00:00',
                updated_at: '2026-12-21T18:01:00',
            },
        });
        const overwriteBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Overwrite Server');
        expect(overwriteBtn).toBeDefined();
        await act(async () => {
            overwriteBtn!.click();
        });
        expect(apiMocks.updateNucleotideSequence).toHaveBeenLastCalledWith('seq-1', expect.objectContaining({
            expected_version: 3,
            expected_revision_id: 'rev-3',
        }));
        expect(latestShelf.staleConflict).toBeNull();
        expect(latestTabs.isDirty).toBe(false);

        // Trigger 409 again and resolve via Save as Copy
        await act(async () => {
            latestTabs.setSequenceData((cur) => ({ ...cur, sequence: 'ACGTACGTGGGGTTTT' }), 'Append TTTT');
        });
        apiMocks.updateNucleotideSequence.mockRejectedValueOnce(make409Error({
            code: 'stale_sequence_revision',
            message: 'Modified again.',
            expected_version: 4,
            expected_revision_id: 'rev-4',
            current_version: 5,
            current_revision_id: 'rev-5',
            current_name: 'pCas_v5',
            current_updated_at: '2026-12-21T18:02:00',
        }));
        await act(async () => {
            await latestShelf.saveSequence();
        });
        expect(latestShelf.staleConflict?.currentVersion).toBe(5);

        apiMocks.createNucleotideSequence.mockResolvedValueOnce({
            data: {
                id: 'seq-copy',
                name: 'pCas (copy)',
                description: null,
                sequence: 'ACGTACGTGGGGTTTT',
                sequence_type: 'dna',
                molecule_strandedness: 'double',
                molecule_orientation: 'not_applicable',
                molecule_label: 'dsDNA',
                is_circular: false,
                length: 16,
                features: [],
                primers: [],
                organism: null,
                accession: null,
                source_file: null,
                gc_content: 50,
                parent_id: null,
                operation: null,
                operation_params: null,
                version: 1,
                current_revision_id: 'rev-copy-1',
                created_at: '2026-12-21T18:03:00',
                updated_at: '2026-12-21T18:03:00',
            },
        });
        const copyBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Save as Copy');
        expect(copyBtn).toBeDefined();
        await act(async () => {
            copyBtn!.click();
        });
        expect(apiMocks.createNucleotideSequence).toHaveBeenCalledWith(expect.objectContaining({
            name: 'pCas (copy)',
            sequence: 'ACGTACGTGGGGTTTT',
        }));
        expect(latestShelf.staleConflict).toBeNull();
        expect(latestTabs.selectedSequenceId).toBe('seq-copy');
    });

    it('routes legacy ?sequence_id=&revision_id= onto read-only exact revision opener and honors ?panel=alignment', async () => {
        let latestTabs!: ReturnType<typeof useWorkspaceTabs>;

        apiMocks.fetchMolecularRevision.mockResolvedValue({
            sequence_id: 'seq-legacy',
            document_id: 'seq-legacy',
            document_name: 'LegacyPlasmid',
            revision_id: 'rev-legacy-1',
            revision_number: 1,
            relation: 'historical',
            change_kind: 'create',
            content_sha256: 'abc123',
            created_at: '2026-12-21T10:00:00Z',
            parent_revision_id: null,
            operation_id: null,
            created_by: 'alice',
            provenance: {},
            reopen_destination: {
                path: '/designer',
                params: { sequence_id: 'seq-legacy', revision_id: 'rev-legacy-1' },
            },
            snapshot: {
                name: 'LegacyPlasmid',
                sequence: 'ACGTACGTACGT',
                sequence_type: 'dna',
                is_circular: true,
                features: [],
                primers: [],
            },
        });

        function Harness() {
            const query = useMolecularQuery();
            const tabs = useWorkspaceTabs({
                exactMolecularRevision: query.exactMolecularRevision,
                requestedMolecularSequenceId: query.requestedMolecularSequenceId,
                requestedMolecularRevisionId: query.requestedMolecularRevisionId,
                hasExactMolecularPair: query.hasExactMolecularPair,
                molecularOpenRequestApproved: query.molecularOpenRequestApproved,
                setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
            });
            const shelf = useSequenceShelfAndPersistence(query, tabs);
            useMolecularDeepLinksAndRestore(query, tabs, shelf, vi.fn());
            latestTabs = tabs;
            return null;
        }

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/designer?sequence_id=seq-legacy&revision_id=rev-legacy-1&panel=alignment']}>
                        <Harness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        await vi.waitFor(() => {
            expect(latestTabs.activeWorkspace?.exactMolecularRevision?.revision_id).toBe('rev-legacy-1');
        });
        expect(latestTabs.isExactMolecularAuthority).toBe(true);
        expect(latestTabs.activeWorkspace?.title).toBe('LegacyPlasmid · r1 (read-only)');
        expect(latestTabs.activePanel).toBe('align');
        expect(apiMocks.fetchNucleotideSequence).not.toHaveBeenCalled();
    });

    it('does NOT create a duplicate via POST /api/sequences/ when server import fails with transport error', async () => {
        let latestShelf!: ReturnType<typeof useSequenceShelfAndPersistence>;

        function Harness() {
            const query = useMolecularQuery();
            const tabs = useWorkspaceTabs({
                exactMolecularRevision: query.exactMolecularRevision,
                requestedMolecularSequenceId: query.requestedMolecularSequenceId,
                requestedMolecularRevisionId: query.requestedMolecularRevisionId,
                hasExactMolecularPair: query.hasExactMolecularPair,
                molecularOpenRequestApproved: query.molecularOpenRequestApproved,
                setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
            });
            latestShelf = useSequenceShelfAndPersistence(query, tabs);
            return null;
        }

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/designer']}>
                        <Harness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        apiMocks.commitMolBioSequenceImport.mockRejectedValueOnce(new Error('Network timeout after server commit'));
        const dnaFile = new File(['>DupGuard\nACGTACGTACGT\n'], 'dup_guard.fasta', { type: 'text/plain' });
        Object.defineProperty(dnaFile, 'text', { value: async () => '>DupGuard\nACGTACGTACGT\n' });

        await act(async () => {
            await latestShelf.handleImport(dnaFile, 'preserve');
        });

        expect(apiMocks.commitMolBioSequenceImport).toHaveBeenCalledTimes(1);
        expect(apiMocks.createNucleotideSequence).not.toHaveBeenCalled();
        expect(latestShelf.workspaceNotice?.tone).toBe('error');
        expect(latestShelf.workspaceNotice?.message).toContain('No duplicate construct was created');
    });

    it('isolates target-bound NGS alignment handoffs between Construct A and Construct B', () => {
        stageMolBioAlignmentHandoff({
            queryName: 'NGS_Clone_A',
            querySequence: 'ATGCGTATGC',
            sourceJobId: 'ngs-job-1',
            referenceSequenceId: 'seq-A',
            referenceRevisionId: 'rev-A',
        });

        // Opening Construct B must NOT consume Construct A's handoff.
        expect(consumeMolBioAlignmentHandoff('seq-B')).toBeNull();
        expect(peekMolBioAlignmentHandoff()?.targetSequenceId).toBe('seq-A');

        // Opening Construct A consumes it cleanly.
        const consumed = consumeMolBioAlignmentHandoff('seq-A');
        expect(consumed).not.toBeNull();
        expect(consumed?.queryName).toBe('NGS_Clone_A');
        expect(consumed?.transferId).toBeTruthy();
        expect(peekMolBioAlignmentHandoff()).toBeNull();
    });

    it('hides NGS picker and Compare in NGS link when sequencingEnabled is false', async () => {
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData()}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    sequencingEnabled={false}
                    ngsHandoffHref="/ngs?molbio_sequence_id=seq-1"
                />,
            );
        });

        expect(host.querySelector('select[aria-label="Load NGS run consensus"]')).toBeNull();
        expect(host.textContent).not.toContain('Compare in NGS');
    });

    it('supports Save Alignment POST and read-only reopen for both full and legacy summary-only records', async () => {
        const alignResult = {
            reference_name: 'RefConstruct',
            query_name: 'QueryConstruct',
            reference_sequence: 'ACGTACGT',
            query_sequence: 'ACGTAGGT',
            reference_aligned: 'ACGTACGT',
            query_aligned: 'ACGTAGGT',
            midline: '|||||.||',
            score: 14,
            mode: 'global',
            strand: 'forward',
            reference_start: 0,
            reference_end: 8,
            query_start: 0,
            query_end: 8,
            alignment_length: 8,
            matches: 7,
            mismatches: 1,
            gap_columns: 0,
            identity_pct: 87.5,
            ungapped_identity: 87.5,
            reference_coverage: 100,
            query_coverage: 100,
            variants: [{
                type: 'substitution',
                start: 5,
                end: 6,
                query_start: 5,
                query_end: 6,
                reference: 'C',
                query: 'G',
                label: '6C>G',
                length: 1,
            }],
        };
        apiMocks.alignMolBioSequences.mockResolvedValueOnce({ data: alignResult });
        apiMocks.saveMolBioAlignment.mockResolvedValueOnce({
            data: {
                operation_id: 'op-align-1',
                operation_kind: 'alignment',
                title: 'RefConstruct vs QueryConstruct',
                created_at: '2026-12-21T18:00:00Z',
                reference_sequence_id: 'seq-ref',
                reference_revision_id: 'rev-ref',
                query_sequence_id: 'seq-qry',
                query_revision_id: 'rev-qry',
                score: 14,
                identity_pct: 87.5,
                variant_count: 1,
                has_full_result: true,
                result: alignResult,
                reopen_href: '/designer?section=experiments&molbio_operation_id=op-align-1',
            },
        });

        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData({ name: 'RefConstruct', sequence: 'ACGTACGT', currentRevisionId: 'rev-ref' })}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    selectedSequenceId="seq-ref"
                    isDirty={false}
                    comparisonTargets={[{
                        id: 'tab-qry',
                        label: 'QueryConstruct',
                        sequence: 'ACGTAGGT',
                        circular: false,
                        sequenceType: 'dna',
                        sequenceId: 'seq-qry',
                        revisionId: 'rev-qry',
                        isDirty: false,
                    }]}
                />,
            );
        });

        // Select saved comparator tab
        const comparatorSelect = [...host.querySelectorAll('select')].find((s) =>
            [...s.options].some((o) => o.value === 'tab-qry'),
        );
        expect(comparatorSelect).toBeDefined();
        await act(async () => {
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!;
            setter.call(comparatorSelect!, 'tab-qry');
            comparatorSelect!.dispatchEvent(new Event('change', { bubbles: true }));
        });

        // Run Alignment
        const runBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Run Alignment');
        expect(runBtn).toBeDefined();
        await act(async () => {
            runBtn!.click();
        });

        // Save Alignment
        const saveBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Save Alignment');
        expect(saveBtn).toBeDefined();
        expect(saveBtn!.disabled).toBe(false);
        await act(async () => {
            saveBtn!.click();
        });

        expect(apiMocks.saveMolBioAlignment).toHaveBeenCalledWith(expect.objectContaining({
            reference_sequence_id: 'seq-ref',
            reference_revision_id: 'rev-ref',
            query_sequence_id: 'seq-qry',
            query_revision_id: 'rev-qry',
        }));
        expect(host.textContent).toContain('op-align-1');
        expect(host.querySelector('a[href="/designer?section=experiments&molbio_operation_id=op-align-1"]')).not.toBeNull();

        // Read-only reopen: full saved alignment
        const fullRecord: SavedAlignmentDetail = {
            operation_id: 'op-align-1',
            operation_kind: 'alignment',
            title: 'RefConstruct vs QueryConstruct',
            created_at: '2026-12-21T18:00:00Z',
            reference_sequence_id: 'seq-ref',
            reference_revision_id: 'rev-ref',
            reference_name: 'RefConstruct',
            query_sequence_id: 'seq-qry',
            query_revision_id: 'rev-qry',
            query_name: 'QueryConstruct',
            score: 14,
            identity_pct: 87.5,
            variant_count: 1,
            has_full_result: true,
            result: alignResult,
            reopen_href: '/designer?section=experiments&molbio_operation_id=op-align-1',
        };
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData()}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    savedAlignmentRecord={fullRecord}
                    readOnly
                />,
            );
        });
        expect(host.textContent).toContain('Saved alignment · Read-only');
        expect(host.textContent).toContain('Rendered Alignment');
        expect(host.textContent).toContain('6C>G');
        const annotateBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Annotate Variants');
        expect(annotateBtn?.disabled).toBe(true);

        // Read-only reopen: legacy summary-only saved alignment
        const legacyRecord: SavedAlignmentDetail = {
            ...fullRecord,
            operation_id: 'op-align-legacy',
            has_full_result: false,
            result: null,
        };
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData()}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    savedAlignmentRecord={legacyRecord}
                    readOnly
                />,
            );
        });
        expect(host.textContent).toContain('summary metrics only');
        expect(host.textContent).not.toContain('Rendered Alignment');
    });

    it('supports circular origin-spanning sequenceEdits instead of mutating the complement', () => {
        const circularSeq = {
            name: 'Circle',
            sequence: '0123456789',
            circular: true,
            sequenceType: 'dna' as const,
            features: [],
            primers: [],
        };

        // Delete [8..10) + [0..2) -> keeps '234567'
        const deleted = applyDeleteEdit(circularSeq, 8, 2);
        expect(deleted.sequence).toBe('234567');

        // Replace [8..10) + [0..2) with 'AA' -> 'AA234567'
        const replaced = applyReplaceEdit(circularSeq, 8, 2, 'AA');
        expect(replaced.sequence).toBe('AA234567');

        // Reverse [8..10) + [0..2) ('8901' -> '1098') -> tail='10', head='98' -> '9823456710'
        const transformed = applyTransformEdit(circularSeq, 8, 2, 'reverse');
        expect(transformed.sequence).toBe('9823456710');
    });

    it('exports minus-strand origin-spanning primers in GenBank complement(join(start+1..n, 1..end)) order', () => {
        const exported = genbankPrimerFeatures(
            [{
                name: 'RevWrap',
                sequence: 'ACGTACGTACGTACGTACGT',
                start: 90,
                end: 10,
                strand: -1,
                sites: [
                    { start: 90, end: 100, strand: -1 },
                    { start: 0, end: 10, strand: -1 },
                ],
            }],
            100,
            true,
        );
        expect(exported).toHaveLength(1);
        expect(exported[0].strand).toBe(-1);
        expect(exported[0].locations).toEqual([
            { start: 90, end: 100 },
            { start: 0, end: 10 },
        ]);
    });

    it('fixes E-box regex in SearchPanel, legacy wrapped features, non-RC strand preservation, nicking boundary, and setOrigin primer merge', async () => {
        await act(async () => {
            root.render(
                <SearchPanel
                    sequenceData={makeSequenceData({ sequence: 'AAAAACACGTGTTTTT' })}
                    onHighlight={vi.fn()}
                />,
            );
        });

        const motifsTab = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Motifs');
        await act(async () => { motifsTab!.click(); });
        const regulatoryBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('Regulatory'));
        await act(async () => { regulatoryBtn!.click(); });
        const eboxBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.includes('E-box'));
        await act(async () => { eboxBtn!.click(); });

        const searchInput = host.querySelector<HTMLInputElement>('input[type="text"]');
        expect(searchInput?.value).toBe('CA[ACGT]{2}TG');
        expect(new RegExp(searchInput!.value).test('CACGTG')).toBe(true);

        // Legacy wrapped feature normalization
        const wrapped = normalizeLegacyWrappedFeature(
            { id: 'f1', name: 'WrapGene', type: 'CDS', start: 90, end: 10, strand: 1 },
            100,
        );
        expect(wrapped.segments).toEqual([{ start: 90, end: 100 }, { start: 0, end: 10 }]);

        // Non-RC transforms preserve feature strand
        const revFeature = transformFeatureForSelection(
            { id: 'f2', name: 'F', type: 'CDS', start: 2, end: 6, strand: 1 },
            0,
            10,
            'reverse',
        );
        expect(revFeature.strand).toBe(1);
        const rcFeature = transformFeatureForSelection(
            { id: 'f2', name: 'F', type: 'CDS', start: 2, end: 6, strand: 1 },
            0,
            10,
            'reverse_complement',
        );
        expect(rcFeature.strand).toBe(-1);

        // Minus-strand nicking marker boundary has no -1 bp offset
        const nickMarkers = buildNickingMapAnnotations({
            occurrences: [{
                occurrence_id: 'occ-1',
                enzyme_id: 'Nt.BspQI',
                canonical_name: 'Nt.BspQI',
                certainty: 'exact',
                orientation: 'forward',
                site_segments: [[0, 7]],
                double_strand_events: [],
                nicks: [{ status: 'complete', strand: 'top', boundary: 3 }],
            } as any],
            selectedEnzymes: ['Nt.BspQI'],
            sequenceLength: 10,
            sourceDisplayStrand: 'plus',
            resolvedDisplayStrand: 'minus',
        });
        expect(nickMarkers).toHaveLength(1);
        expect(nickMarkers[0].start).toBe(7);

        // setOrigin re-merges adjacent primer segments
        const rotated = setOrigin({
            sequence: 'A'.repeat(100),
            circular: true,
            sequenceType: 'dna',
            features: [],
            primers: [{
                start: 90,
                end: 10,
                strand: 1,
                sites: [
                    { start: 90, end: 100, strand: 1 },
                    { start: 0, end: 10, strand: 1 },
                ],
            }],
        }, 50);
        expect(rotated.primers?.[0].sites).toEqual([{ start: 40, end: 60, strand: 1 }]);
    });

    it('advances currentRevisionId in reconcileSavedHistory while typing during save and preserves baseVersion/baseRevisionId across undo', async () => {
        const initial = makeSequenceData({ name: 'pBase', sequence: 'ACGTACGT', version: 2, currentRevisionId: 'rev-2' });
        const state0 = createHistoryState(initial, 'Open pBase');
        const submitted = historyReducer(state0, {
            type: 'SET',
            payload: { ...initial, sequence: 'ACGTACGTAA' },
            label: 'Edit 1',
        });
        const whileSaving = historyReducer(submitted, {
            type: 'SET',
            payload: { ...submitted.present, sequence: 'ACGTACGTAACC' },
            label: 'Edit 2 while saving',
        });
        const saved = makeSequenceData({
            name: 'pBase',
            sequence: 'ACGTACGTAA',
            version: 3,
            currentRevisionId: 'rev-3',
        });

        const reconciled = reconcileSavedHistory(submitted, whileSaving, saved);
        expect(reconciled.present.sequence).toBe('ACGTACGTAACC');
        expect(reconciled.present.version).toBe(3);
        expect(reconciled.present.currentRevisionId).toBe('rev-3');
        expect(reconciled.past[reconciled.past.length - 1]).toBe(saved);

        // Verify baseVersion / baseRevisionId survive undoing to an earlier snapshot before the next save
        let latestTabs!: ReturnType<typeof useWorkspaceTabs>;
        let latestShelf!: ReturnType<typeof useSequenceShelfAndPersistence>;

        function Harness() {
            const query = useMolecularQuery();
            const tabs = useWorkspaceTabs({
                exactMolecularRevision: query.exactMolecularRevision,
                requestedMolecularSequenceId: query.requestedMolecularSequenceId,
                requestedMolecularRevisionId: query.requestedMolecularRevisionId,
                hasExactMolecularPair: query.hasExactMolecularPair,
                molecularOpenRequestApproved: query.molecularOpenRequestApproved,
                setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
            });
            const shelf = useSequenceShelfAndPersistence(query, tabs);
            latestTabs = tabs;
            latestShelf = shelf;
            return null;
        }

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/designer']}>
                        <Harness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        apiMocks.fetchNucleotideSequence.mockResolvedValueOnce({
            data: {
                id: 'seq-base',
                name: 'pBase',
                description: null,
                sequence: 'ACGTACGT',
                sequence_type: 'dna',
                molecule_strandedness: 'double',
                molecule_orientation: 'not_applicable',
                molecule_label: 'dsDNA',
                is_circular: false,
                length: 8,
                features: [],
                primers: [],
                organism: null,
                accession: null,
                source_file: null,
                gc_content: 50,
                parent_id: null,
                operation: null,
                operation_params: null,
                version: 2,
                current_revision_id: 'rev-2',
                created_at: '2026-12-21T18:00:00',
                updated_at: '2026-12-21T18:00:00',
            },
        });
        await act(async () => {
            await latestShelf.loadSequence('seq-base');
        });
        expect(latestTabs.activeWorkspace?.baseVersion).toBe(2);
        expect(latestTabs.activeWorkspace?.baseRevisionId).toBe('rev-2');

        await act(async () => {
            latestTabs.setSequenceData((cur) => ({ ...cur, sequence: 'ACGTACGTAA' }), 'Append AA');
        });

        apiMocks.updateNucleotideSequence.mockResolvedValueOnce({
            data: {
                id: 'seq-base',
                name: 'pBase',
                description: null,
                sequence: 'ACGTACGTAA',
                sequence_type: 'dna',
                molecule_strandedness: 'double',
                molecule_orientation: 'not_applicable',
                molecule_label: 'dsDNA',
                is_circular: false,
                length: 10,
                features: [],
                primers: [],
                organism: null,
                accession: null,
                source_file: null,
                gc_content: 40,
                parent_id: null,
                operation: null,
                operation_params: null,
                version: 3,
                current_revision_id: 'rev-3',
                created_at: '2026-12-21T18:00:00',
                updated_at: '2026-12-21T18:01:00',
            },
        });
        await act(async () => {
            await latestShelf.saveSequence();
        });
        expect(latestTabs.activeWorkspace?.baseVersion).toBe(3);
        expect(latestTabs.activeWorkspace?.baseRevisionId).toBe('rev-3');

        // Undo back to the v2/rev-2 snapshot and save again; CAS headers must still use v3/rev-3!
        await act(async () => {
            latestTabs.undo();
        });
        expect(latestTabs.sequenceData.version).toBe(2);
        expect(latestTabs.sequenceData.currentRevisionId).toBe('rev-2');

        apiMocks.updateNucleotideSequence.mockResolvedValueOnce({
            data: {
                id: 'seq-base',
                name: 'pBase',
                description: null,
                sequence: 'ACGTACGT',
                sequence_type: 'dna',
                molecule_strandedness: 'double',
                molecule_orientation: 'not_applicable',
                molecule_label: 'dsDNA',
                is_circular: false,
                length: 8,
                features: [],
                primers: [],
                organism: null,
                accession: null,
                source_file: null,
                gc_content: 50,
                parent_id: null,
                operation: null,
                operation_params: null,
                version: 4,
                current_revision_id: 'rev-4',
                created_at: '2026-12-21T18:00:00',
                updated_at: '2026-12-21T18:02:00',
            },
        });
        await act(async () => {
            await latestShelf.saveSequence();
        });
        expect(apiMocks.updateNucleotideSequence).toHaveBeenLastCalledWith('seq-base', expect.objectContaining({
            expected_version: 3,
            expected_revision_id: 'rev-3',
        }));
        expect(latestTabs.activeWorkspace?.baseVersion).toBe(4);
        expect(latestTabs.activeWorkspace?.baseRevisionId).toBe('rev-4');
    });

    it('enforces targetRevisionId and transferId dedupe in consumeMolBioAlignmentHandoff and renders dirty NGS hint and non-double-counted selection reopen coords in AlignmentPanel', async () => {
        stageMolBioAlignmentHandoff({
            queryName: 'NGS_Rev_A',
            querySequence: 'ATGCGTATGC',
            sourceJobId: 'ngs-job-rev',
            transferId: 'tx-rev-1',
            referenceSequenceId: 'seq-A',
            referenceRevisionId: 'rev-A',
        });

        // Wrong revision on same sequence must NOT consume the handoff.
        expect(consumeMolBioAlignmentHandoff('seq-A', 'rev-B')).toBeNull();
        expect(peekMolBioAlignmentHandoff()?.targetRevisionId).toBe('rev-A');

        // Matching sequence + revision consumes cleanly.
        const consumed = consumeMolBioAlignmentHandoff('seq-A', 'rev-A');
        expect(consumed).not.toBeNull();
        expect(consumed?.transferId).toBe('tx-rev-1');

        // Re-staging the same transferId is deduped and not consumed a second time.
        stageMolBioAlignmentHandoff({
            queryName: 'NGS_Rev_A',
            querySequence: 'ATGCGTATGC',
            sourceJobId: 'ngs-job-rev',
            transferId: 'tx-rev-1',
            referenceSequenceId: 'seq-A',
            referenceRevisionId: 'rev-A',
        });
        expect(consumeMolBioAlignmentHandoff('seq-A', 'rev-A')).toBeNull();

        // Dirty inline note beside Compare in NGS link
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData({ currentRevisionId: 'rev-A' })}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    selectedSequenceId="seq-A"
                    isDirty={true}
                    ngsHandoffHref="/ngs?molbio_sequence_id=seq-A"
                />,
            );
        });
        expect(host.textContent).toContain('(unsaved edits — save first to compare latest)');

        // Reopen selection-slice alignment with new backend format (slice-local storedResult.reference_start)
        const slicedRecord: SavedAlignmentDetail = {
            operation_id: 'op-slice-new',
            operation_kind: 'alignment',
            title: 'Sliced Align',
            created_at: '2026-12-21T18:00:00Z',
            reference_sequence_id: 'seq-ref',
            reference_revision_id: 'rev-ref',
            reference_name: 'RefConstruct',
            query_sequence_id: 'seq-qry',
            query_revision_id: 'rev-qry',
            query_name: 'QueryConstruct',
            reference_start: 100,
            reference_end: 120,
            score: 16,
            identity_pct: 100,
            variant_count: 0,
            has_full_result: true,
            result: {
                reference_sequence: 'ACGTACGTACGTACGTACGT',
                query_sequence: 'ACGTACGT',
                reference_aligned: 'ACGTACGT',
                query_aligned: 'ACGTACGT',
                midline: '||||||||',
                score: 16,
                mode: 'placement',
                strand: 'forward',
                reference_start: 4,
                reference_end: 12,
                slice_reference_start: 100,
                slice_reference_end: 120,
                query_start: 0,
                query_end: 8,
                alignment_length: 8,
                matches: 8,
                mismatches: 0,
                gap_columns: 0,
                identity_pct: 100,
                ungapped_identity: 100,
                reference_coverage: 40,
                query_coverage: 100,
                variants: [],
            },
            reopen_href: '/designer?section=experiments&molbio_operation_id=op-slice-new',
        };
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData()}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    savedAlignmentRecord={slicedRecord}
                    readOnly
                />,
            );
        });
        // 100 + 4 = 104 (1-based 105) .. 100 + 12 = 112
        expect(host.textContent).toContain('Ref 105');
        expect(host.textContent).toContain('112');

        // Legacy pre-fix record where storedResult.reference_start/end were overwritten with slice bounds [100, 120]
        const legacySlicedRecord: SavedAlignmentDetail = {
            ...slicedRecord,
            operation_id: 'op-slice-legacy',
            result: {
                ...(slicedRecord.result as Record<string, unknown>),
                slice_reference_start: undefined,
                slice_reference_end: undefined,
                reference_start: 100,
                reference_end: 120,
                reference_aligned: 'ACGTACGTACGTACGTACGT',
                query_aligned: 'ACGTACGTACGTACGTACGT',
                midline: '||||||||||||||||||||',
                query_end: 20,
                alignment_length: 20,
            },
        };
        await act(async () => {
            root.render(
                <AlignmentPanel
                    sequenceData={makeSequenceData()}
                    selection={null}
                    onHighlight={vi.fn()}
                    onAddFeatures={vi.fn()}
                    savedAlignmentRecord={legacySlicedRecord}
                    readOnly
                />,
            );
        });
        // Must render 101..120, NOT double-counted 201..220
        expect(host.textContent).toContain('Ref 101');
        expect(host.textContent).not.toContain('Ref 201');
    });

    it('reuses stable import idempotencyKey across retries and warns when reused record metadata differs', async () => {
        let latestShelf!: ReturnType<typeof useSequenceShelfAndPersistence>;

        function Harness() {
            const query = useMolecularQuery();
            const tabs = useWorkspaceTabs({
                exactMolecularRevision: query.exactMolecularRevision,
                requestedMolecularSequenceId: query.requestedMolecularSequenceId,
                requestedMolecularRevisionId: query.requestedMolecularRevisionId,
                hasExactMolecularPair: query.hasExactMolecularPair,
                molecularOpenRequestApproved: query.molecularOpenRequestApproved,
                setMolecularQueryForWorkspace: query.setMolecularQueryForWorkspace,
            });
            latestShelf = useSequenceShelfAndPersistence(query, tabs);
            return null;
        }

        await act(async () => {
            root.render(
                <QueryClientProvider client={queryClient}>
                    <MemoryRouter initialEntries={['/designer']}>
                        <Harness />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        const fileText = '>ImportedName Imported description\nACGTACGTACGT\n';
        const fastaFile = new File([fileText], 'retry_meta.fasta', { type: 'text/plain' });
        Object.defineProperty(fastaFile, 'text', { value: async () => fileText });

        apiMocks.commitMolBioSequenceImport.mockRejectedValueOnce(new Error('Temporary network error'));
        await act(async () => {
            await latestShelf.handleImport(fastaFile, 'preserve');
        });

        apiMocks.commitMolBioSequenceImport.mockResolvedValueOnce({
            data: {
                records: [{
                    sequence_id: 'seq-existing',
                    name: 'ExistingConstruct',
                    description: 'Original description',
                    sequence: 'ACGTACGTACGT',
                    topology: 'circular',
                    revision_id: 'rev-existing',
                    revision_number: 1,
                    features: [],
                    reused_existing_revision: true,
                }],
            },
        });
        await act(async () => {
            await latestShelf.handleImport(fastaFile, 'preserve');
        });

        expect(apiMocks.commitMolBioSequenceImport).toHaveBeenCalledTimes(2);
        const firstKey = apiMocks.commitMolBioSequenceImport.mock.calls[0][0].idempotency_key;
        const secondKey = apiMocks.commitMolBioSequenceImport.mock.calls[1][0].idempotency_key;
        expect(firstKey).toBeTruthy();
        expect(secondKey).toBe(firstKey);
        expect(latestShelf.workspaceNotice?.tone).toBe('warning');
        expect(latestShelf.workspaceNotice?.message).toContain('without overwriting its metadata');
        expect(latestShelf.workspaceNotice?.message).toContain('name');
        expect(latestShelf.workspaceNotice?.message).toContain('description');
        expect(latestShelf.workspaceNotice?.message).toContain('topology');
    });

    it('renders inline role=alert errors in EditPanel without calling window.alert and clears them on input change', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
        const onSequenceChange = vi.fn();

        await act(async () => {
            root.render(
                <EditPanel
                    sequenceData={makeSequenceData({ sequence: 'ACGTACGT' })}
                    selection={{ start: 0, end: 4 }}
                    onSequenceChange={onSequenceChange}
                />,
            );
        });

        // Invalid Replace on default Edit tab
        const replaceArea = host.querySelector<HTMLTextAreaElement>('textarea[placeholder="Enter replacement sequence..."]')!;
        const setTextareaValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!;
        await act(async () => {
            setTextareaValue.call(replaceArea, 'ACGT123!');
            replaceArea.dispatchEvent(new Event('input', { bubbles: true }));
        });
        const replaceBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Replace')!;
        await act(async () => {
            replaceBtn.click();
        });
        expect(alertSpy).not.toHaveBeenCalled();
        expect(onSequenceChange).not.toHaveBeenCalled();
        expect(host.querySelector('[role="alert"]')?.textContent).toContain('Invalid characters in sequence');

        // Typing clears the inline error
        await act(async () => {
            setTextareaValue.call(replaceArea, 'ACGT');
            replaceArea.dispatchEvent(new Event('input', { bubbles: true }));
        });
        expect(host.querySelector('[role="alert"]')).toBeNull();

        // Switch to Insert tab and trigger invalid Insert
        const insertTab = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'insert')!;
        await act(async () => {
            insertTab.click();
        });
        const insertArea = host.querySelector<HTMLTextAreaElement>('textarea[placeholder="Paste or type sequence..."]')!;
        await act(async () => {
            setTextareaValue.call(insertArea, 'ZZZ');
            insertArea.dispatchEvent(new Event('input', { bubbles: true }));
        });
        const insertBtn = [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Insert Sequence')!;
        await act(async () => {
            insertBtn.click();
        });
        expect(alertSpy).not.toHaveBeenCalled();
        expect(onSequenceChange).not.toHaveBeenCalled();
        expect(host.querySelector('[role="alert"]')?.textContent).toContain('Invalid characters in sequence');
    });

    it('computes IUPAC-weighted GC in gcTrackPolicy matching calculateGcPercentPrecise', () => {
        const seq = 'ATGCCGSSWWNNRYBVDH';
        const sums = buildBasePrefixSums(seq);

        expect(windowGcFromPrefix(sums, 0, seq.length)).toBeCloseTo(calculateGcPercentPrecise(seq), 8);
        // S (G/C) = 100%, W (A/T) = 0%, N/R/Y = 50%, B/V = 66.67%, D/H = 33.33%
        expect(windowGcFromPrefix(buildBasePrefixSums('SSSS'), 0, 4)).toBeCloseTo(100, 8);
        expect(windowGcFromPrefix(buildBasePrefixSums('WWWW'), 0, 4)).toBeCloseTo(0, 8);
        expect(windowGcFromPrefix(buildBasePrefixSums('NNNN'), 0, 4)).toBeCloseTo(50, 8);
        expect(windowGcFromPrefix(buildBasePrefixSums('BV'), 0, 2)).toBeCloseTo((2 / 3) * 100, 8);
        expect(windowGcFromPrefix(buildBasePrefixSums('DH'), 0, 2)).toBeCloseTo((1 / 3) * 100, 8);
    });
});
