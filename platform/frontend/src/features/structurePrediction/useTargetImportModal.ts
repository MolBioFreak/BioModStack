import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';
import { uploadFile } from '../../lib/api';
import type { LigandEntry } from '../../components/LigandSelector';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { ResidueRef } from '../../structureViewer/contracts/structureIdentity.js';
import { buildTargetPreviewSelections, resolveTargetPreviewSource } from '../../components/structurePredictionUiState.js';
import {
    findResidueByAuthorNumber,
    findResidueBySeqIndex,
    getModelByNumber,
    parseStructureContent,
    parseStructureFile,
    type Chain,
    type ParsedPDB,
    type StructureFormat,
} from '../../utils/pdbUtils';
import { canonicalTargetSourceName, parseContentDispositionFilename, sanitizeSequenceInput } from './helpers';
import type { FocusedResidueState, TargetGeometryMode } from './types';

interface UseTargetImportModalParams {
    initialValues?: Record<string, UntypedApiValue>;
    sequence: string;
    sequenceName: string;
    primaryChainId: string;
    setSequence: Dispatch<SetStateAction<string>>;
    setSequenceName: Dispatch<SetStateAction<string>>;
    setPrimaryChainId: Dispatch<SetStateAction<string>>;
    setLigands: Dispatch<SetStateAction<LigandEntry[]>>;
    setContinuationSource: Dispatch<SetStateAction<UntypedApiValue>>;
    setContinuationChain: Dispatch<SetStateAction<string>>;
    boltzTargetGeometryMode: TargetGeometryMode;
    protenixTargetGeometryMode: TargetGeometryMode;
    setBoltzTargetGeometryMode: Dispatch<SetStateAction<TargetGeometryMode>>;
    setProtenixTargetGeometryMode: Dispatch<SetStateAction<TargetGeometryMode>>;
    onImportedChainNames?: (labels: Record<string, string>) => void;
}

export function useTargetImportModal({
    initialValues,
    sequence,
    sequenceName,
    primaryChainId,
    setSequence,
    setSequenceName,
    setPrimaryChainId,
    setLigands,
    setContinuationSource,
    setContinuationChain,
    boltzTargetGeometryMode,
    protenixTargetGeometryMode,
    setBoltzTargetGeometryMode,
    setProtenixTargetGeometryMode,
    onImportedChainNames,
}: UseTargetImportModalParams) {
    const [targetSource, setTargetSource] = useState<SelectedTarget | null>((initialValues?.target_source as SelectedTarget | null) || null);
    const [targetSourcePath, setTargetSourcePath] = useState<string | null>(
        initialValues?.fixed_target_source_path || initialValues?.target_source?.path || null,
    );
    const [targetPreviewUrl, setTargetPreviewUrl] = useState<string | null>(null);
    const targetPreviewBlobRef = useRef<string | null>(null);
    const [targetSourceChainId, setTargetSourceChainId] = useState<string | null>(
        String(initialValues?.fixed_target_source_chains || initialValues?.primary_chain_id || initialValues?.target_chains || '')
            .split(',')
            .map((token: string) => token.trim())
            .find(Boolean) || null,
    );
    const [targetSourceSequence, setTargetSourceSequence] = useState<string>(String(initialValues?.fixed_target_source_sequence || ''));
    const [targetStructure, setTargetStructure] = useState<ParsedPDB | null>(null);
    const [targetDetectedFormat, setTargetDetectedFormat] = useState<StructureFormat | null>(null);
    const [targetContentType, setTargetContentType] = useState<string | null>(null);
    const [selectedSeqPositions, setSelectedSeqPositions] = useState<Set<number>>(new Set());
    const [focusedResidue, setFocusedResidue] = useState<FocusedResidueState | null>(null);
    const [importError, setImportError] = useState<string | null>(null);
    const [geometryResetNotice, setGeometryResetNotice] = useState<string | null>(null);
    const [selectedTargetModel, setSelectedTargetModel] = useState<number | null>(() => {
        const raw = initialValues?.fixed_target_model_number ?? initialValues?.target_model_number;
        const parsed = Number(raw);
        return Number.isFinite(parsed) && parsed >= 1 ? parsed : 1;
    });

    const [modalDetectedFormat, setModalDetectedFormat] = useState<StructureFormat | null>(null);
    const [modalContentType, setModalContentType] = useState<string | null>(null);
    const [showInputModal, setShowInputModal] = useState(false);
    const [inputModalTab, setInputModalTab] = useState<'library' | 'pdb'>('library');
    const importTargetRef = useRef<'primary' | 'additional'>('primary');
    const [modalTargetSource, setModalTargetSource] = useState<SelectedTarget | null>(null);
    const [modalPreviewUrl, setModalPreviewUrl] = useState<string | null>(null);
    const modalPreviewBlobRef = useRef<string | null>(null);
    const [modalParsedStructure, setModalParsedStructure] = useState<ParsedPDB | null>(null);
    const [modalSelectedModel, setModalSelectedModel] = useState<number>(1);
    const [parsedChains, setParsedChains] = useState<Chain[]>([]);
    const [selectedChainIndices, setSelectedChainIndices] = useState<Set<number>>(new Set());
    const [sequenceToSave, setSequenceToSave] = useState<{ sequence: string; name: string } | null>(null);

    const fixedTargetAvailable = Boolean(targetSourceChainId && targetSource);

    const replacePreviewBlobUrl = (
        ref: MutableRefObject<string | null>,
        setter: (value: string | null) => void,
        nextUrl: string | null,
    ) => {
        if (ref.current && ref.current !== nextUrl) URL.revokeObjectURL(ref.current);
        ref.current = nextUrl;
        setter(nextUrl);
    };

    const clearTargetPreview = () => replacePreviewBlobUrl(targetPreviewBlobRef, setTargetPreviewUrl, null);
    const clearModalPreview = () => replacePreviewBlobUrl(modalPreviewBlobRef, setModalPreviewUrl, null);
    const adoptModalPreviewForTarget = () => {
        const nextUrl = modalPreviewBlobRef.current;
        modalPreviewBlobRef.current = null;
        setModalPreviewUrl(null);
        replacePreviewBlobUrl(targetPreviewBlobRef, setTargetPreviewUrl, nextUrl);
    };

    useEffect(() => () => {
        if (targetPreviewBlobRef.current) URL.revokeObjectURL(targetPreviewBlobRef.current);
        if (modalPreviewBlobRef.current) URL.revokeObjectURL(modalPreviewBlobRef.current);
    }, []);

    useEffect(() => {
        if (!modalParsedStructure) {
            setParsedChains([]);
            return;
        }
        const activeModel = getModelByNumber(modalParsedStructure, modalSelectedModel);
        setParsedChains(activeModel?.chains ?? modalParsedStructure.chains ?? []);
    }, [modalParsedStructure, modalSelectedModel]);

    const closePdbModalState = () => {
        clearModalPreview();
        setModalTargetSource(null);
        setModalParsedStructure(null);
        setModalDetectedFormat(null);
        setModalContentType(null);
        setModalSelectedModel(1);
        setParsedChains([]);
        setSelectedChainIndices(new Set());
        setImportError(null);
    };

    const clearTargetSource = () => {
        setTargetSource(null);
        setTargetSourcePath(null);
        clearTargetPreview();
        setTargetSourceChainId(null);
        setTargetSourceSequence('');
        setTargetStructure(null);
        setTargetDetectedFormat(null);
        setTargetContentType(null);
        setSelectedSeqPositions(new Set());
        setFocusedResidue(null);
        setGeometryResetNotice(null);
        setPrimaryChainId('A');
        setBoltzTargetGeometryMode('flexible');
        setProtenixTargetGeometryMode('flexible');
    };

    const openPrimaryInputModal = () => {
        importTargetRef.current = 'primary';
        setInputModalTab('library');
        setShowInputModal(true);
    };

    const openSaveToLibraryModal = () => {
        setSequenceToSave({ sequence, name: sequenceName });
        setInputModalTab('library');
        setShowInputModal(true);
    };

    const openAdditionalProteinModal = () => {
        importTargetRef.current = 'additional';
        setInputModalTab('library');
        setShowInputModal(true);
    };

    const closeInputModal = () => {
        setImportError(null);
        setShowInputModal(false);
    };

    const targetPreview = targetSource
        ? resolveTargetPreviewSource({
            previewUrl: targetPreviewUrl,
            stagedPath: targetSourcePath,
            targetSource,
            detectedFormat: targetDetectedFormat,
            contentType: targetContentType,
        })
        : { structureUrl: null, format: 'pdb' as const };
    const activeTargetModel = targetStructure ? getModelByNumber(targetStructure, selectedTargetModel) : null;
    const activeTargetChain = useMemo<Chain | null>(() => {
        const chains = activeTargetModel?.chains ?? targetStructure?.chains ?? [];
        if (chains.length === 0) return null;
        const wantedId = (targetSourceChainId || primaryChainId || '').trim();
        const byId = wantedId ? chains.find((c) => c.id === wantedId) : undefined;
        const normalizedSeq = sanitizeSequenceInput(sequence);
        if (byId && (!normalizedSeq || byId.sequence === normalizedSeq)) return byId;
        const bySeq = normalizedSeq ? chains.find((c) => c.sequence === normalizedSeq) : undefined;
        return bySeq ?? byId ?? chains[0] ?? null;
    }, [activeTargetModel, targetStructure, targetSourceChainId, primaryChainId, sequence]);

    const selectedResidueRefs = useMemo<ResidueRef[]>(() => {
        if (!activeTargetChain || selectedSeqPositions.size === 0) return [];
        const refs: ResidueRef[] = [];
        for (const seqIndex of Array.from(selectedSeqPositions).sort((a, b) => a - b)) {
            const residue = findResidueBySeqIndex(activeTargetChain, seqIndex);
            if (!residue) continue;
            refs.push({
                documentId: 'primary',
                authAsymId: residue.authAsymId || residue.chainId,
                authSeqId: residue.resNum,
                insertionCode: residue.iCode,
                labelAsymId: residue.labelAsymId,
                labelSeqId: residue.labelSeqId,
            });
        }
        return refs;
    }, [activeTargetChain, selectedSeqPositions]);

    const handle3DResidueClick = useCallback((ref: ResidueRef) => {
        if (!activeTargetChain) return;
        const clickedChain = ref.authAsymId ?? ref.labelAsymId;
        if (clickedChain && clickedChain !== activeTargetChain.id && clickedChain !== activeTargetChain.residues[0]?.labelAsymId) return;
        const byAuth = ref.authSeqId !== undefined ? findResidueByAuthorNumber(activeTargetChain, ref.authSeqId, ref.insertionCode) : undefined;
        const byLabel = !byAuth && ref.labelSeqId !== undefined ? activeTargetChain.residues.find((r) => r.labelSeqId === ref.labelSeqId) : undefined;
        const matched = byAuth ?? byLabel;
        const seqIndex = matched?.seqIndex;
        if (!matched || !seqIndex) return;
        setSelectedSeqPositions((prev) => {
            const next = new Set(prev);
            if (next.has(seqIndex)) next.delete(seqIndex);
            else next.add(seqIndex);
            return next;
        });
        setFocusedResidue({ seqIndex, aa: matched.aa, residue: matched });
    }, [activeTargetChain]);

    const handlePrimarySequenceEdit = useCallback((nextRaw: string, nextSequence: string) => {
        setSequence(nextRaw);
        if (targetSource && targetSourceSequence) {
            const changed = sanitizeSequenceInput(nextSequence) !== sanitizeSequenceInput(targetSourceSequence);
            if (changed && (boltzTargetGeometryMode !== 'flexible' || protenixTargetGeometryMode !== 'flexible')) {
                setBoltzTargetGeometryMode('flexible');
                setProtenixTargetGeometryMode('flexible');
                setGeometryResetNotice('Target geometry mode was reset to Flexible because the primary sequence changed from the imported structure chain.');
            } else if (!changed) {
                setGeometryResetNotice(null);
            }
        }
    }, [targetSource, targetSourceSequence, boltzTargetGeometryMode, protenixTargetGeometryMode, setSequence, setBoltzTargetGeometryMode, setProtenixTargetGeometryMode]);

    const activeModalModel = modalParsedStructure ? getModelByNumber(modalParsedStructure, modalSelectedModel) : null;
    const modalPreview = modalTargetSource
        ? resolveTargetPreviewSource({
            previewUrl: modalPreviewUrl,
            stagedPath: modalTargetSource.path || null,
            targetSource: modalTargetSource,
            detectedFormat: modalDetectedFormat,
            contentType: modalContentType,
        })
        : { structureUrl: null, format: 'pdb' as const };
    const modalPreviewSelections = buildTargetPreviewSelections(
        Array.from(selectedChainIndices).map((index) => (activeModalModel?.chains ?? parsedChains)[index]?.id),
    );

    const resolveTargetStructurePath = async () => {
        if (targetSourcePath) return targetSourcePath;
        if (!targetSource) return null;
        if (targetSource.path) {
            setTargetSourcePath(targetSource.path);
            return targetSource.path;
        }
        let sourceFile = targetSource.file ?? null;
        if (!sourceFile && targetSource.url) {
            const response = await fetch(targetSource.url);
            if (!response.ok) throw new Error(`Failed to fetch target structure (${response.status})`);
            const contentType = response.headers?.get?.('content-type') || '';
            const headerName = parseContentDispositionFilename(response.headers?.get?.('content-disposition') || null);
            const blob = await response.blob();
            const resolvedName = canonicalTargetSourceName(targetSource, contentType || blob.type, headerName);
            const isCifFile = resolvedName.toLowerCase().endsWith('.cif') || resolvedName.toLowerCase().endsWith('.mmcif');
            sourceFile = new File([blob], resolvedName, { type: contentType || blob.type || (isCifFile ? 'chemical/x-mmcif' : 'chemical/x-pdb') });
        }
        if (!sourceFile) return null;
        const response = await uploadFile('inputs/structure_prediction', sourceFile);
        const uploadedPath = response.data?.path || `inputs/structure_prediction/${sourceFile.name}`;
        setTargetSourcePath(uploadedPath);
        return uploadedPath;
    };

    const handlePdbSelect = async (target: SelectedTarget | null) => {
        if (!target) return;
        setImportError(null);
        try {
            let parsed: ParsedPDB & { format: StructureFormat };
            let nextModalPreviewUrl: string | null = null;
            let resolvedContentType: string | null = null;
            if (target.type === 'upload' && target.file) {
                const file = target.file;
                resolvedContentType = file.type || null;
                nextModalPreviewUrl = URL.createObjectURL(file);
                parsed = await parseStructureFile(file);
            } else if (target.url) {
                const response = await fetch(target.url);
                if (!response.ok) throw new Error(`Failed to fetch structure (${response.status})`);
                const contentType = response.headers?.get?.('content-type') || '';
                const headerName = parseContentDispositionFilename(response.headers?.get?.('content-disposition') || null);
                const rawText = await response.text();
                const resolvedName = canonicalTargetSourceName(target, contentType, headerName, rawText.slice(0, 4096));
                const isCif = resolvedName.toLowerCase().endsWith('.cif') || resolvedName.toLowerCase().endsWith('.mmcif');
                resolvedContentType = contentType || (isCif ? 'chemical/x-mmcif' : 'chemical/x-pdb');
                parsed = parseStructureContent(rawText, resolvedName || resolvedContentType || undefined);
            } else {
                return;
            }
            const defaultModelNumber = parsed.models[0]?.modelNumber ?? 1;
            if (nextModalPreviewUrl) replacePreviewBlobUrl(modalPreviewBlobRef, setModalPreviewUrl, nextModalPreviewUrl);
            else clearModalPreview();
            setContinuationSource(undefined);
            setContinuationChain('');
            setModalTargetSource(target);
            setModalParsedStructure(parsed);
            setModalDetectedFormat(parsed.format);
            setModalContentType(resolvedContentType);
            setModalSelectedModel(defaultModelNumber);
            const cleanName = target.name.replace(/[.](?:pdb|cif|mmcif)$/i, '');
            setSequenceName(cleanName);

            if (parsed.chains.length === 1) {
                const onlyChain = parsed.chains[0];
                const parsedName = onlyChain.name?.trim() || '';
                if (importTargetRef.current === 'additional') {
                    setLigands((prev) => [...prev, { id: onlyChain.id, type: 'protein', sequence: onlyChain.sequence, name: parsedName || `Chain ${onlyChain.id}` }]);
                    if (parsedName) onImportedChainNames?.({ [onlyChain.id]: parsedName });
                } else {
                    setTargetSource(target);
                    setTargetSourcePath(target.path || null);
                    setTargetDetectedFormat(parsed.format);
                    setTargetContentType(resolvedContentType);
                    adoptModalPreviewForTarget();
                    setSequence(onlyChain.sequence);
                    setSequenceName(parsedName || cleanName);
                    setPrimaryChainId(onlyChain.id || 'A');
                    setTargetSourceChainId(onlyChain.id || 'A');
                    setTargetSourceSequence(onlyChain.sequence);
                    setTargetStructure(parsed);
                    setSelectedTargetModel(defaultModelNumber);
                    setSelectedSeqPositions(new Set());
                    setFocusedResidue(null);
                    setGeometryResetNotice(null);
                    if (parsedName) onImportedChainNames?.({ [onlyChain.id || 'A']: parsedName });
                }
                setShowInputModal(false);
                closePdbModalState();
            } else if (parsed.chains.length > 1) {
                setSequenceName(cleanName);
                setSelectedChainIndices(new Set());
            } else {
                setImportError('No protein chains found in structure file.');
            }
        } catch (err) {
            console.error('Failed to parse structure:', err);
            setImportError(err instanceof Error ? err.message : 'Failed to parse structure file.');
        }
    };

    const handleMultiChainImport = () => {
        const sourceChains = activeModalModel?.chains ?? parsedChains;
        const selectedChains = sourceChains.filter((_, i) => selectedChainIndices.has(i));
        if (selectedChains.length === 0) return;
        selectedChains.sort((a, b) => a.id.localeCompare(b.id));
        const importedNames: Record<string, string> = {};
        for (const c of selectedChains) {
            const parsedName = c.name?.trim();
            if (parsedName) importedNames[c.id] = parsedName;
        }
        if (importTargetRef.current === 'additional') {
            const newLigands: LigandEntry[] = selectedChains.map((c) => ({ id: c.id, type: 'protein', sequence: c.sequence, name: c.name?.trim() || `Chain ${c.id}` }));
            setLigands((prev) => [...prev, ...newLigands]);
            if (Object.keys(importedNames).length > 0) onImportedChainNames?.(importedNames);
            setShowInputModal(false);
            closePdbModalState();
            return;
        }
        if (modalTargetSource) {
            setTargetSource(modalTargetSource);
            setTargetSourcePath(modalTargetSource.path || null);
        }
        adoptModalPreviewForTarget();
        const primary = selectedChains[0];
        setSequence(primary.sequence);
        if (primary.name?.trim()) setSequenceName(primary.name.trim());
        setPrimaryChainId(primary.id || 'A');
        setTargetSourceChainId(primary.id || 'A');
        setTargetSourceSequence(primary.sequence);
        setTargetStructure(modalParsedStructure);
        setTargetDetectedFormat(modalDetectedFormat ?? modalParsedStructure?.format ?? null);
        setTargetContentType(modalContentType);
        setSelectedTargetModel(modalSelectedModel);
        setSelectedSeqPositions(new Set());
        setFocusedResidue(null);
        setGeometryResetNotice(null);
        const others = selectedChains.slice(1);
        if (others.length > 0) {
            const newLigands: LigandEntry[] = others.map((c) => ({ id: c.id, type: 'protein', sequence: c.sequence, name: c.name?.trim() || `Chain ${c.id}` }));
            setLigands((prev) => [...prev, ...newLigands]);
        }
        if (Object.keys(importedNames).length > 0) onImportedChainNames?.(importedNames);
        setShowInputModal(false);
        closePdbModalState();
    };

    const toggleChainSelection = (index: number) => {
        const next = new Set(selectedChainIndices);
        if (next.has(index)) next.delete(index);
        else next.add(index);
        setSelectedChainIndices(next);
    };

    const handleLibrarySequenceSelect = (seq: { sequence: string; name: string }) => {
        if (importTargetRef.current === 'additional') {
            setLigands((prev) => [...prev, {
                id: String.fromCharCode(66 + prev.length),
                type: 'protein',
                sequence: seq.sequence,
                name: seq.name || `Protein Chain (${seq.sequence.length}aa)`,
            }]);
        } else {
            setSequence(seq.sequence);
            setSequenceName(seq.name);
            clearTargetSource();
        }
        setImportError(null);
        setShowInputModal(false);
    };

    return {
        targetSource, targetSourcePath, targetSourceChainId, targetSourceSequence, targetStructure,
        selectedSeqPositions, setSelectedSeqPositions, focusedResidue, setFocusedResidue,
        importError, geometryResetNotice, selectedTargetModel, setSelectedTargetModel,
        showInputModal, inputModalTab, setInputModalTab, modalParsedStructure, modalSelectedModel, setModalSelectedModel,
        parsedChains, selectedChainIndices, sequenceToSave, fixedTargetAvailable,
        targetPreview, activeTargetModel, activeTargetChain, selectedResidueRefs,
        modalPreview, modalPreviewSelections,
        closePdbModalState, clearTargetSource, openPrimaryInputModal, openSaveToLibraryModal,
        openAdditionalProteinModal, closeInputModal, handle3DResidueClick, handlePrimarySequenceEdit,
        resolveTargetStructurePath, handlePdbSelect, handleMultiChainImport, toggleChainSelection,
        handleLibrarySequenceSelect,
    };
}
