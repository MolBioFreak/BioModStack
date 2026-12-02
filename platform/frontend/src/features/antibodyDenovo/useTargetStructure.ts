import { useCallback, useEffect, useRef, useState } from 'react';
import { extractChain, uploadFile } from '../../lib/api';
import { getModelByNumber, type Chain, type ParsedPDB } from '../../utils/pdbUtils';
import { acquireBC2Source, parseBC2Document, readBC2Source } from '../../lib/bindcraft2StructureInputs';
import { createLatestAsyncResourceController } from '../../lib/latestAsyncResource';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import {
    buildAvailableResidueKeySet,
    buildFilesApiUrl,
    getSavedResidueSelection,
    getSavedTargetModelNumber,
    omitTargetFile,
} from './helpers';
import type { RestoringSelection } from './types';

export const useTargetStructure = (initialValues?: Record<string, UntypedApiValue>) => {
    const [targetPdb, setTargetPdb] = useState<File | null>(null);
    const [targetSource, setTargetSource] = useState<Omit<SelectedTarget, 'file'> | null>(null);
    const [isUploading, setIsUploading] = useState(false);
    const [uploadedPath, setUploadedPath] = useState<string | null>(null);
    const [uploadedFile, setUploadedFile] = useState<File | null>(null);
    const uploadedFileRef = useRef<File | null>(null);
    const [parsedTargetStructure, setParsedTargetStructure] = useState<ParsedPDB | null>(null);
    const [targetFormat, setTargetFormat] = useState<'pdb' | 'cif'>('pdb');
    const [parsedChains, setParsedChains] = useState<Chain[]>([]);
    const [selectedTargetModel, setSelectedTargetModel] = useState<number | null>(
        Number.isFinite(Number(initialValues?.target_model_number))
            ? Number(initialValues?.target_model_number)
            : 1
    );
    const [selectedChain, setSelectedChain] = useState<string | null>(null);
    const [selectedResidues, setSelectedResidues] = useState<Set<string>>(new Set());
    const [isParsing, setIsParsing] = useState(false);
    const [pdbBlobUrl, setPdbBlobUrl] = useState<string | null>(null);
    const [retainedSourceError, setRetainedSourceError] = useState('');

    const pdbBlobUrlRef = useRef<string | null>(null);
    const targetLoadControllerRef = useRef(createLatestAsyncResourceController());
    const targetParseControllerRef = useRef(createLatestAsyncResourceController());
    const restoringSelectionRef = useRef<RestoringSelection | null>(null);

    const replacePdbBlobUrl = useCallback((nextUrl: string | null) => {
        if (pdbBlobUrlRef.current) URL.revokeObjectURL(pdbBlobUrlRef.current);
        pdbBlobUrlRef.current = nextUrl;
        setPdbBlobUrl(nextUrl);
    }, []);

    useEffect(() => () => {
        if (pdbBlobUrlRef.current) URL.revokeObjectURL(pdbBlobUrlRef.current);
        pdbBlobUrlRef.current = null;
        targetLoadControllerRef.current.dispose();
        targetParseControllerRef.current.dispose();
    }, []);

    const loadPdbFileFromUrl = useCallback(async (url: string, fallbackName: string) => {
        const content = await readBC2Source({ url, name: fallbackName });
        const cif = content.includes('_atom_site.');
        const extension = cif ? 'cif' : 'pdb';
        const fileName = /\.(pdb|cif|mmcif)$/i.test(fallbackName) ? fallbackName : `${fallbackName}.${extension}`;
        return new File([content], fileName, { type: cif ? 'chemical/x-mmcif' : 'chemical/x-pdb' });
    }, []);

    const queueRestoredSelection = useCallback((saved: Record<string, UntypedApiValue>) => {
        const residues = getSavedResidueSelection(saved);
        const chainDeclared = Object.hasOwn(saved, 'selected_chain');
        const rawChain = chainDeclared ? saved.selected_chain : saved.antigen_chains ?? null;
        const chain = typeof rawChain === 'string'
            ? rawChain === '' ? '' : rawChain.split(',').map((token) => token.trim()).find(Boolean) || null
            : null;
        const savedModel = getSavedTargetModelNumber(saved);
        restoringSelectionRef.current = { chain, chainDeclared, residues, modelNumber: savedModel };
        if (savedModel != null) {
            setSelectedTargetModel(savedModel);
        }
        if (chainDeclared || chain) setSelectedChain(chain);
        setSelectedResidues(new Set(residues));
    }, []);

    const restoreTargetFromSaved = useCallback(async (saved: Record<string, UntypedApiValue>) => {
        const loadToken = targetLoadControllerRef.current.begin();
        const savedSource = saved.target_source as Omit<SelectedTarget, 'file'> | undefined;
        const savedUploadedPath = typeof saved.uploaded_path === 'string' ? saved.uploaded_path : '';
        const rawPath = (Object.hasOwn(saved, 'target_pdb') ? String(saved.target_pdb ?? '') : savedUploadedPath || savedSource?.path || '').trim();
        setRetainedSourceError('');
        const rcsbMatch = rawPath.match(/(?:^|\/)([a-z0-9]{4})\.pdb$/i);

        const fetchUrl = rawPath ? buildFilesApiUrl('download', rawPath) : Object.hasOwn(saved, 'target_pdb') ? '' : savedSource?.url || '';
        const sourceType = savedSource?.type || 'preset';

        if (!rawPath && !fetchUrl) {
            return;
        }

        const sourceName = savedSource?.name || rawPath.split('/').pop() || 'target.pdb';
        setUploadedPath(savedUploadedPath || (sourceType === 'upload' ? rawPath : null));
        setTargetSource({
            ...savedSource,
            type: (sourceType || 'preset') as SelectedTarget['type'],
            url: fetchUrl || undefined,
            path: rawPath || undefined,
            designId: savedSource?.designId,
            pdbId: savedSource?.pdbId || rcsbMatch?.[1]?.toUpperCase(),
            name: sourceName,
        });

        if (!fetchUrl) return;

        try {
            const file = await loadPdbFileFromUrl(fetchUrl, sourceName);
            if (!targetLoadControllerRef.current.isCurrent(loadToken)) return;
            setTargetPdb(file);
        } catch (error) {
            if (targetLoadControllerRef.current.isCurrent(loadToken)) {
                setRetainedSourceError(error instanceof Error ? error.message : String(error));
            }
        }
    }, [loadPdbFileFromUrl]);

    // Parse the uploaded/selected target structure once per source, preserving all available models.
    useEffect(() => {
        const parseToken = targetParseControllerRef.current.begin();
        if (!targetPdb) {
            setParsedTargetStructure(null);
            setParsedChains([]);
            setIsParsing(false);
            if (!restoringSelectionRef.current) {
                setSelectedChain(null);
                setSelectedTargetModel(1);
                setSelectedResidues(new Set());
            }
            return;
        }

        setIsParsing(true);

        targetPdb.text().then((content) => parseBC2Document(content, targetPdb.name))
            .then((document) => {
                if (!targetParseControllerRef.current.isCurrent(parseToken)) return;
                setTargetFormat(document.format === 'cif' ? 'cif' : 'pdb');
                const result: ParsedPDB = {
                    chains: document.models[0]?.chains || [],
                    models: document.models.map((model, index) => ({
                        index,
                        modelNumber: model.number,
                        label: `Model ${model.number}`,
                        chains: model.chains,
                        content: model.content,
                    })),
                };
                setParsedTargetStructure(result);
                const queuedModel = restoringSelectionRef.current?.modelNumber ?? null;
                setSelectedTargetModel((currentModel) => {
                    if (queuedModel !== null) return queuedModel;
                    const resolvedModel = getModelByNumber(result, currentModel) ?? result.models[0] ?? null;
                    return resolvedModel?.modelNumber ?? 1;
                });
                console.log(
                    '[ANTIBODY_DENOVO] Parsed target PDB models:',
                    result.models.map((model) => `${model.label}:${model.chains.map((c) => `${c.id}:${c.length}aa`).join('|')}`)
                );
            })
            .catch((err) => {
                if (!targetParseControllerRef.current.isCurrent(parseToken)) return;
                console.error('[ANTIBODY_DENOVO] Failed to parse PDB:', err);
                setParsedTargetStructure(null);
                setParsedChains([]);
            })
            .finally(() => {
                if (targetParseControllerRef.current.isCurrent(parseToken)) setIsParsing(false);
            });
    }, [targetPdb]);

    // Keep the active target chains/viewer content aligned to the currently selected model.
    useEffect(() => {
        if (!parsedTargetStructure) {
            replacePdbBlobUrl(null);
            return;
        }

        const activeModel = getModelByNumber(parsedTargetStructure, selectedTargetModel);
        if (!activeModel) {
            setParsedChains([]);
            setSelectedChain(null);
            replacePdbBlobUrl(null);
            return;
        }

        const chainIds = activeModel.chains.map((chain) => chain.id);
        const availableResidues = buildAvailableResidueKeySet(activeModel.chains);
        const queuedRestore = restoringSelectionRef.current;

        setParsedChains(activeModel.chains);
        replacePdbBlobUrl(URL.createObjectURL(new Blob([activeModel.content], { type: 'text/plain' })));

        setSelectedChain((current) => {
            if (activeModel.chains.length === 0) return null;
            if (queuedRestore?.chainDeclared || queuedRestore?.chain) return queuedRestore.chain;
            if (!current || !chainIds.includes(current)) {
                return activeModel.chains.reduce((a, b) => (a.length > b.length ? a : b)).id;
            }
            return current;
        });
        setSelectedResidues((current) => new Set(
            queuedRestore?.residues
            ?? Array.from(current).filter((key) => availableResidues.has(key))
        ));
        restoringSelectionRef.current = null;
    }, [parsedTargetStructure, replacePdbBlobUrl, selectedTargetModel]);

    const handleFileUpload = useCallback(async (file: File) => {
        setIsUploading(true);
        try {
            const response = await uploadFile('inputs/antibody', file);
            const path = response.data?.path || `inputs/antibody/${file.name}`;
            uploadedFileRef.current = file;
            setUploadedFile(file);
            setUploadedPath(path);
            console.log('[ANTIBODY_DENOVO] File uploaded:', path, response);
            return path;
        } catch (error) {
            console.error('[ANTIBODY_DENOVO] Upload failed:', error);
            alert('Failed to upload PDB file. Please try again.');
            throw error;
        } finally {
            setIsUploading(false);
        }
    }, []);

    const availableTargetModels = parsedTargetStructure?.models ?? [];
    const activeTargetModel = parsedTargetStructure ? getModelByNumber(parsedTargetStructure, selectedTargetModel) : null;
    const activeTargetResidues = buildAvailableResidueKeySet(parsedChains);

    const resolveTargetPdbPathForLaunch = async (allowSkipFallback: boolean = false, skipFallbackPath?: string) => {
        let pdbPath = targetSource?.path || (uploadedFileRef.current === targetPdb ? uploadedPath : null);
        if (!pdbPath && targetPdb) {
            pdbPath = await handleFileUpload(targetPdb);
        }
        if (!pdbPath && allowSkipFallback && skipFallbackPath) {
            pdbPath = skipFallbackPath;
        }
        if (!pdbPath) {
            throw new Error('Failed to determine PDB file path');
        }

        if (selectedChain && (parsedChains.length > 1 || availableTargetModels.length > 1)) {
            const extractResult = await extractChain(
                pdbPath,
                selectedChain,
                undefined,
                selectedTargetModel ?? undefined
            );
            pdbPath = extractResult.data.output_path;
        }

        return pdbPath;
    };

    const handleSelectTarget = async (target: SelectedTarget | null) => {
        const loadToken = targetLoadControllerRef.current.begin();
        targetParseControllerRef.current.begin();
        restoringSelectionRef.current = null;
        setRetainedSourceError('');
        setSelectedChain(null);
        setSelectedResidues(new Set());
        setSelectedTargetModel(1);
        uploadedFileRef.current = null;
        setUploadedFile(null);
        setUploadedPath(null);
        setTargetPdb(null);
        setTargetSource(null);
        if (!target) return;

        if (target.type === 'upload' && target.file) {
            if (!targetLoadControllerRef.current.isCurrent(loadToken)) return;
            setTargetPdb(target.file);
            const reference = omitTargetFile(target);
            setTargetSource(reference);
            try {
                const prepared = await acquireBC2Source(target);
                if (!targetLoadControllerRef.current.isCurrent(loadToken)) return;
                uploadedFileRef.current = target.file;
                setUploadedFile(target.file);
                setUploadedPath(prepared.path);
                setTargetSource({ ...reference, path: prepared.path });
            } catch (error) {
                if (targetLoadControllerRef.current.isCurrent(loadToken)) {
                    window.alert(`Source upload failed: ${error instanceof Error ? error.message : String(error)}`);
                }
            }
        } else if (target.url) {
            const sourceReference = omitTargetFile(target);
            setTargetSource({
                ...sourceReference,
                type: target.type,
                name: target.name,
                url: target.url,
                path: target.path,
                designId: target.designId,
                pdbId: target.pdbId,
            });
            try {
                const res = await fetch(target.url);
                if (!res.ok) throw new Error(`Failed to load target (${res.status})`);
                const blob = await res.blob();
                if (!targetLoadControllerRef.current.isCurrent(loadToken)) return;
                const content = await blob.text();
                const document = await parseBC2Document(content, target.path || target.name);
                if (!targetLoadControllerRef.current.isCurrent(loadToken)) return;
                const extension = document.format === 'cif' ? 'cif' : 'pdb';
                const baseName = target.name.replace(/\.(pdb|cif|mmcif)$/i, '');
                const file = new File([content], `${baseName}.${extension}`, {
                    type: document.format === 'cif' ? 'chemical/x-mmcif' : 'chemical/x-pdb',
                });
                setTargetPdb(file);
            } catch (err) {
                if (targetLoadControllerRef.current.isCurrent(loadToken)) {
                    console.error('Failed to fetch target:', err);
                }
            }
        }
    };

    return {
        targetPdb,
        setTargetPdb,
        targetSource,
        setTargetSource,
        isUploading,
        setIsUploading,
        uploadedPath,
        setUploadedPath,
        uploadedFile,
        uploadedFileRef,
        parsedTargetStructure,
        targetFormat,
        parsedChains,
        selectedTargetModel,
        setSelectedTargetModel,
        selectedChain,
        setSelectedChain,
        selectedResidues,
        setSelectedResidues,
        isParsing,
        pdbBlobUrl,
        retainedSourceError,
        setRetainedSourceError,
        loadPdbFileFromUrl,
        queueRestoredSelection,
        restoreTargetFromSaved,
        handleFileUpload,
        resolveTargetPdbPathForLaunch,
        handleSelectTarget,
        availableTargetModels,
        activeTargetModel,
        activeTargetResidues,
    };
};
