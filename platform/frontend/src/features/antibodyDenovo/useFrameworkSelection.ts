import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { downloadSabdabFramework, type CDRAnnotationResponse } from '../../lib/api';
import { parsePDBFile, type Chain } from '../../utils/pdbUtils';
import { createLatestAsyncResourceController } from '../../lib/latestAsyncResource';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { FrameworkEditorState } from '../../components/FrameworkEditor';
import { buildFilesApiUrl, normalizeChainId, resolveFrameworkChains } from './helpers';
import type { FrameworkType, ViewerMode } from './types';

interface UseFrameworkSelectionParams {
    initialValues?: Record<string, UntypedApiValue>;
    loadPdbFileFromUrl: (url: string, fallbackName: string) => Promise<File>;
}

export const useFrameworkSelection = ({
    initialValues,
    loadPdbFileFromUrl,
}: UseFrameworkSelectionParams) => {
    const [frameworkType, setFrameworkType] = useState<FrameworkType>('standard-fv');
    const [customFrameworkFile, setCustomFrameworkFile] = useState<File | null>(null);
    const [customFrameworkPath, setCustomFrameworkPath] = useState<string | null>(null);
    const [customFrameworkSource, setCustomFrameworkSource] = useState<SelectedTarget | undefined>(
        initialValues?.custom_framework_source
    );
    useEffect(() => {
        setCustomFrameworkSource(initialValues?.custom_framework_source);
    }, [initialValues]);
    const [sabdabFramework, setSabdabFramework] = useState<SelectedFramework | null>(null);
    const [detectedCDRs, setDetectedCDRs] = useState<CDRAnnotationResponse | null>(null);
    const [isDetectingCDRs, setIsDetectingCDRs] = useState(false);
    const [frameworkProtection, setFrameworkProtection] = useState<FrameworkEditorState>({
        protectedPositions: [],
        protectTetrad: true,
        protectDisulfides: true,
        protectFrContacts: false,
    });
    const [parsedFrameworkChains, setParsedFrameworkChains] = useState<Chain[]>([]);
    const [show3DViewer, setShow3DViewer] = useState(false);
    const [viewerMode, setViewerMode] = useState<ViewerMode>('target');
    const [frameworkPdbUrl, setFrameworkPdbUrl] = useState<string | null>(null);

    const frameworkPdbObjectUrlRef = useRef<string | null>(null);
    const frameworkLoadControllerRef = useRef(createLatestAsyncResourceController());

    const replaceFrameworkPdbUrl = useCallback((nextUrl: string | null) => {
        if (frameworkPdbObjectUrlRef.current) URL.revokeObjectURL(frameworkPdbObjectUrlRef.current);
        frameworkPdbObjectUrlRef.current = nextUrl?.startsWith('blob:') ? nextUrl : null;
        setFrameworkPdbUrl(nextUrl);
    }, []);

    useEffect(() => () => {
        if (frameworkPdbObjectUrlRef.current) URL.revokeObjectURL(frameworkPdbObjectUrlRef.current);
        frameworkPdbObjectUrlRef.current = null;
        frameworkLoadControllerRef.current.dispose();
    }, []);

    const loadSabdabFrameworkFile = useCallback(async (pdbCode: string, fallbackName: string) => {
        const response = await downloadSabdabFramework(pdbCode, {
            scheme: 'imgt',
            convert_hlt: true,
            include_content: true,
        });
        const data = response.data as UntypedApiValue;
        if (!data?.pdb_content) {
            throw new Error(`No PDB content returned for SAbDab framework ${pdbCode}`);
        }
        const blob = new Blob([data.pdb_content], { type: 'text/plain' });
        const fileName = fallbackName.toLowerCase().endsWith('.pdb') ? fallbackName : `${fallbackName}.pdb`;
        return {
            file: new File([blob], fileName, { type: 'chemical/x-pdb' }),
            url: URL.createObjectURL(blob),
            filePath: data.file_path as string | undefined,
        };
    }, []);

    const restoreFrameworkPreview = useCallback(async (saved: Record<string, UntypedApiValue>) => {
        const loadToken = frameworkLoadControllerRef.current.begin();
        const savedFramework = saved.sabdab_framework as SelectedFramework | undefined;
        const savedFrameworkPath = (saved.custom_framework_path || saved.framework_pdb || savedFramework?.filePath || '').trim();

        if (saved.framework_type === 'sabdab' && savedFramework) {
            const preferredSabdabPath = savedFramework.filePath || savedFrameworkPath || null;
            setSabdabFramework({ ...savedFramework, filePath: preferredSabdabPath || savedFramework.filePath });
            setCustomFrameworkPath(preferredSabdabPath);
            setViewerMode('framework');
            setShow3DViewer(true);

            if (savedFramework.pdbContent) {
                const blob = new Blob([savedFramework.pdbContent], { type: 'text/plain' });
                const url = URL.createObjectURL(blob);
                replaceFrameworkPdbUrl(url);
                const fwFile = new File([blob], `${savedFramework.pdbCode || savedFramework.name || 'framework'}.pdb`);
                const parsed = await parsePDBFile(fwFile);
                if (frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                    setParsedFrameworkChains(parsed.chains);
                }
                return;
            }

            if (!savedFramework.pdbCode) return;

            const hydrated = await loadSabdabFrameworkFile(
                savedFramework.pdbCode,
                `${savedFramework.pdbCode || savedFramework.name || 'framework'}.pdb`
            );
            if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                URL.revokeObjectURL(hydrated.url);
                return;
            }
            setSabdabFramework((prev) => prev ? { ...prev, filePath: hydrated.filePath || prev.filePath } : prev);
            setCustomFrameworkPath(hydrated.filePath || preferredSabdabPath);
            replaceFrameworkPdbUrl(hydrated.url);
            const parsed = await parsePDBFile(hydrated.file);
            if (frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                setParsedFrameworkChains(parsed.chains);
            }
            return;
        }

        if (saved.framework_type === 'custom' && savedFrameworkPath) {
            setSabdabFramework(null);
            setCustomFrameworkPath(savedFrameworkPath);
            setViewerMode('framework');
            setShow3DViewer(true);
            const fwUrl = buildFilesApiUrl('download', savedFrameworkPath);
            replaceFrameworkPdbUrl(fwUrl);
            const fwFile = await loadPdbFileFromUrl(fwUrl, savedFrameworkPath.split('/').pop() || 'framework.pdb');
            if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) return;
            setCustomFrameworkFile(fwFile);
            const parsed = await parsePDBFile(fwFile);
            if (frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                setParsedFrameworkChains(parsed.chains);
            }
            return;
        }

        setSabdabFramework(null);
    }, [loadPdbFileFromUrl, loadSabdabFrameworkFile, replaceFrameworkPdbUrl]);

    // Parse custom framework PDB for accurate CDR mapping when uploaded.
    useEffect(() => {
        const loadToken = frameworkLoadControllerRef.current.begin();
        if (frameworkType !== 'custom') return;
        if (!customFrameworkFile) {
            setParsedFrameworkChains([]);
            return;
        }

        parsePDBFile(customFrameworkFile)
            .then((result) => {
                if (frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                    setParsedFrameworkChains(result.chains);
                }
            })
            .catch((err) => {
                if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) return;
                console.error('[ANTIBODY_DENOVO] Failed to parse custom framework PDB:', err);
                setParsedFrameworkChains([]);
            });
    }, [frameworkType, customFrameworkFile]);

    const detectedAntibodyType = String(detectedCDRs?.antibody_type || '').trim().toLowerCase();
    const isSingleDomainFramework = frameworkType === 'nanobody'
        || detectedAntibodyType.includes('vhh')
        || detectedAntibodyType.includes('nanobody');
    const availableDesignLoops = useMemo(() => (isSingleDomainFramework
        ? ['H1', 'H2', 'H3']
        : ['H1', 'H2', 'H3', 'L1', 'L2', 'L3']), [isSingleDomainFramework]);
    const availableDesignLoopKey = availableDesignLoops.join(',');

    const hasFrameworkChainsForCDR = parsedFrameworkChains.length > 0;
    const cdrEditorChains = hasFrameworkChainsForCDR ? parsedFrameworkChains : [];
    const { heavyChain: cdrEditorHeavyChain } = resolveFrameworkChains(parsedFrameworkChains, sabdabFramework);
    const cdrEditorActiveChain = hasFrameworkChainsForCDR
        ? (
            normalizeChainId(sabdabFramework?.hChain) ||
            normalizeChainId(cdrEditorHeavyChain?.id) ||
            normalizeChainId(parsedFrameworkChains[0]?.id) ||
            undefined
        )
        : undefined;

    return {
        frameworkType,
        setFrameworkType,
        customFrameworkFile,
        setCustomFrameworkFile,
        customFrameworkPath,
        setCustomFrameworkPath,
        customFrameworkSource,
        setCustomFrameworkSource,
        sabdabFramework,
        setSabdabFramework,
        detectedCDRs,
        setDetectedCDRs,
        isDetectingCDRs,
        setIsDetectingCDRs,
        frameworkProtection,
        setFrameworkProtection,
        parsedFrameworkChains,
        setParsedFrameworkChains,
        show3DViewer,
        setShow3DViewer,
        viewerMode,
        setViewerMode,
        frameworkPdbUrl,
        frameworkLoadControllerRef,
        replaceFrameworkPdbUrl,
        loadSabdabFrameworkFile,
        restoreFrameworkPreview,
        isSingleDomainFramework,
        availableDesignLoops,
        availableDesignLoopKey,
        hasFrameworkChainsForCDR,
        cdrEditorChains,
        cdrEditorActiveChain,
    };
};
